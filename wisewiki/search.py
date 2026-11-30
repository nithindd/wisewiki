"""wisewiki.search: Local search index (BM25, embeddings), link graph and graph expansion."""

import json
import re
import sys
import threading
import time
from pathlib import Path

from .config import DEFAULT_CONFIG, REV_DIR, SPECIAL, STOP, TEXT_EXT
from .util import FN_DEF, clean_title, links_in, parse_frontmatter, tokens
from .llm import LLM, LLMError, providers
from .metering import Meter, cost_of, price_for
from .privacy import private_titles
from .relations import page_relations
from .util import VaultService


# ───────────────────────────── local search index ─────────────────────────────
# SQLite FTS5 (part of Python's standard library) over every wiki page and raw text file of a notebook,
# ranked with BM25 (title > summary > topics > body). Lives in <notebook>/.wisewiki/search.db, is updated
# incrementally from file mtimes before each search, and can be deleted at any time (`reindex` rebuilds it).

_SEARCH_LOCKS = {}
_FTS5 = None


class SearchIndex:
    WEIGHTS = (0.0, 10.0, 4.0, 3.0, 1.0)      # path, title, summary, topics, body

    def __init__(self, vault):
        self.vault = vault
        self.path = vault.root / ".wisewiki" / "search.db"
        self.lock = _SEARCH_LOCKS.setdefault(str(self.path), threading.Lock())

    @staticmethod
    def available():
        import sqlite3
        global _FTS5
        if _FTS5 is None:
            db = sqlite3.connect(":memory:")
            try:
                db.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
                _FTS5 = True
            except sqlite3.Error:
                _FTS5 = False
            finally:
                db.close()
        return _FTS5

    def _db(self):
        import sqlite3
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.path), timeout=15)
        db.execute("CREATE TABLE IF NOT EXISTS docs(path TEXT PRIMARY KEY, mtime REAL, size INTEGER, kind TEXT, title TEXT, topics TEXT)")
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(path UNINDEXED, title, summary, topics, body, "
                   "tokenize='porter unicode61 remove_diacritics 2')")
        return db

    def _files(self):
        v = self.vault
        if v.wiki.exists():
            for f in v.wiki.rglob("*.md"):
                if not any(part.startswith(".") for part in f.relative_to(v.root).parts):
                    yield f, "page"
        if v.raw.exists():
            for f in v.raw.rglob("*"):
                if f.is_file() and f.suffix.lower() in TEXT_EXT and not any(part.startswith(".") or part == REV_DIR for part in f.relative_to(v.root).parts):
                    yield f, "raw"

    def sync(self, rebuild=False):
        """Bring the index up to date with the files on disk. Returns (added_or_changed, removed)."""
        with self.lock:
            db = self._db()
            try:
                if rebuild:
                    db.execute("DELETE FROM docs")
                    db.execute("DELETE FROM fts")
                known = {r[0]: (r[1], r[2]) for r in db.execute("SELECT path, mtime, size FROM docs")}
                seen, changed = set(), 0
                for f, kind in self._files():
                    rel = f.relative_to(self.vault.root).as_posix()
                    seen.add(rel)
                    st = f.stat()
                    if known.get(rel) == (st.st_mtime, st.st_size):
                        continue
                    text = f.read_text("utf8", errors="replace")[:400_000]
                    meta, body = parse_frontmatter(text) if f.suffix.lower() in (".md", ".markdown") else ({}, text)
                    title = f.stem if kind == "page" else str(meta.get("title") or f.stem)
                    tops = meta.get("topics") or ([meta["topic"]] if meta.get("topic") else [])
                    tops = [str(x) for x in (tops if isinstance(tops, list) else [tops])]
                    db.execute("DELETE FROM fts WHERE path = ?", (rel,))
                    db.execute("INSERT INTO fts(path, title, summary, topics, body) VALUES (?, ?, ?, ?, ?)",
                               (rel, title, str(meta.get("summary") or meta.get("description") or ""), " ".join(tops), body))
                    db.execute("INSERT OR REPLACE INTO docs VALUES (?, ?, ?, ?, ?, ?)",
                               (rel, st.st_mtime, st.st_size, kind, title, json.dumps([x.lower() for x in tops])))
                    changed += 1
                gone = [k for k in known if k not in seen]
                for rel in gone:
                    db.execute("DELETE FROM fts WHERE path = ?", (rel,))
                    db.execute("DELETE FROM docs WHERE path = ?", (rel,))
                db.commit()
                return changed, len(gone)
            finally:
                db.close()

    @staticmethod
    def match_expr(q, mode="or"):
        words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 1 and w not in STOP][:24]
        if not words:
            return ""
        parts = [f'"{w}"' for w in words]
        if mode == "and":
            parts[-1] += "*"                       # search-as-you-type: last word is a prefix
        return (" AND " if mode == "and" else " OR ").join(parts)

    def search(self, q, n=20, kinds=("page",), topic=None, mode="or", snippets=False):
        """Best matches as dicts: path, title, kind, score (higher = better), snippet."""
        expr = self.match_expr(q, mode)
        if not expr:
            return []
        self.sync()
        with self.lock:
            db = self._db()
            try:
                w = ", ".join(str(x) for x in self.WEIGHTS)
                snip = "snippet(fts, 4, '', '', ' … ', 24)" if snippets else "''"
                rows = db.execute(
                    f"SELECT fts.path, docs.title, docs.kind, docs.topics, bm25(fts, {w}) AS r, {snip} "
                    f"FROM fts JOIN docs ON docs.path = fts.path WHERE fts MATCH ? ORDER BY r LIMIT ?",
                    (expr, max(n * 4, 50))).fetchall()
            finally:
                db.close()
        out = []
        for path, title, kind, tops, rank, sn in rows:
            if kind not in kinds:
                continue
            if topic and topic.lower() not in json.loads(tops or "[]"):
                continue
            out.append({"path": path, "title": title, "kind": kind, "score": round(-rank, 6), "snippet": sn})
            if len(out) >= n:
                break
        return out

    # ── optional meaning-based search: one embedding vector per page ──
    def embedder(self):
        cfg = self.vault.config()
        if not cfg.get("embed_model"):
            return None
        provs = providers(cfg, self.vault)
        name = cfg.get("embed_provider") or "local"
        if name not in provs:
            raise LLMError(f"embed_provider '{name}' is not a configured provider")
        p = {**provs[name], "model": cfg["embed_model"]}
        if p["cloud"] and not p.get("api_key"):
            raise LLMError(f"{name} has no API key")
        return p

    def _vec_table(self, db):
        db.execute("CREATE TABLE IF NOT EXISTS vec(path TEXT PRIMARY KEY, mtime REAL, model TEXT, v BLOB)")

    def sync_vectors(self, log=None, batch=32):
        """Embed pages that are new or changed since their vector was made. Returns how many were embedded."""
        import array
        import math
        p = self.embedder()
        if not p:
            return 0
        self.sync()
        cfg = self.vault.config()
        hidden = private_titles(self.vault, cfg) if p["cloud"] else set()
        with self.lock:
            db = self._db()
            try:
                self._vec_table(db)
                have = {r[0]: (r[1], r[2]) for r in db.execute("SELECT path, mtime, model FROM vec")}
                docs = db.execute("SELECT docs.path, docs.mtime, docs.title, fts.summary, substr(fts.body, 1, 1500) "
                                  "FROM docs JOIN fts ON fts.path = docs.path WHERE docs.kind = 'page'").fetchall()
                live = {d[0] for d in docs}
                for gone in [k for k in have if k not in live]:
                    db.execute("DELETE FROM vec WHERE path = ?", (gone,))
                todo = [d for d in docs if have.get(d[0]) != (d[1], p["model"]) and d[2] not in hidden
                        and Path(d[0]).stem.lower() not in SPECIAL]
                db.commit()
            finally:
                db.close()
        if not todo:
            return 0
        if log and len(todo) > batch:
            log(f"  embedding {len(todo)} pages for meaning-based search ({p['name']} · {p['model']})…")
        client, done = LLM(p), 0
        for i in range(0, len(todo), batch):
            chunk = todo[i:i + batch]
            t0 = time.time()
            vecs, used = client.embed([f"{title}\n{summary}\n{body}" for _, _, title, summary, body in chunk])
            if p["cloud"]:
                usd, exact = cost_of({"in": used, "out": 0}, price_for(cfg, p, p["model"]))
                Meter(self.vault).record(run=f"embed-{int(t0)}", op="embed", label="search index", task="embed", provider=p["name"],
                                         model=p["model"], cloud=True, **{"in": used, "out": 0}, usd=usd, exact=exact,
                                         ms=int((time.time() - t0) * 1000), ok=True)
            with self.lock:
                db = self._db()
                try:
                    self._vec_table(db)
                    for (path, mtime, *_), v in zip(chunk, vecs):
                        n = math.sqrt(sum(x * x for x in v)) or 1.0
                        db.execute("INSERT OR REPLACE INTO vec VALUES (?, ?, ?, ?)",
                                   (path, mtime, p["model"], array.array("f", (x / n for x in v)).tobytes()))
                    db.commit()
                finally:
                    db.close()
            done += len(chunk)
        return done

    def semantic(self, q, n=20, topic=None):
        """Pages closest in meaning to q: list of (title, cosine similarity), best first."""
        import array
        import math
        p = self.embedder()
        if not p or not q.strip():
            return []
        self.sync_vectors()
        (qv,), _ = LLM(p).embed([q[:4000]])
        nq = math.sqrt(sum(x * x for x in qv)) or 1.0
        qv = [x / nq for x in qv]
        with self.lock:
            db = self._db()
            try:
                self._vec_table(db)
                rows = db.execute("SELECT vec.path, docs.title, docs.topics, vec.v FROM vec JOIN docs ON docs.path = vec.path "
                                  "WHERE vec.model = ?", (p["model"],)).fetchall()
            finally:
                db.close()
        scored = []
        for path, title, tops, blob in rows:
            if topic and topic.lower() not in json.loads(tops or "[]"):
                continue
            v = array.array("f")
            v.frombytes(blob)
            if len(v) != len(qv):
                continue
            scored.append((sum(a * b for a, b in zip(qv, v)), title))
        scored.sort(reverse=True)
        return [(t, round(s, 4)) for s, t in scored[:n]]

    def vector_count(self):
        if not self.path.exists():
            return 0
        with self.lock:
            db = self._db()
            try:
                self._vec_table(db)
                return db.execute("SELECT COUNT(*) FROM vec").fetchone()[0]
            finally:
                db.close()

    def stats(self):
        if not self.path.exists():
            return {"docs": 0}
        with self.lock:
            db = self._db()
            try:
                return {"docs": db.execute("SELECT COUNT(*) FROM docs").fetchone()[0],
                        "bytes": self.path.stat().st_size}
            finally:
                db.close()


_EMBED_WARNED = set()


_GRAPH_CACHE = {}


def rrf(rankings, k=60):
    """Reciprocal Rank Fusion: merge ranked lists; items high in several lists win."""
    score = {}
    for ranking in rankings:
        for i, x in enumerate(ranking):
            score[x] = score.get(x, 0.0) + 1.0 / (k + i + 1)
    return [x for x, _ in sorted(score.items(), key=lambda kv: -kv[1])]


class Retrieval(VaultService):
    """Finding pages: keyword and meaning search, the link graph and graph expansion.

    Get one with vault.retrieval; the module-level functions below do the same for code written before the package."""

    def link_graph(self):
        """{title: [(neighbour, kind, weight)]} — typed relations (both directions), wikilinks and backlinks between
        content pages. Topic hubs and outputs are left out (they link to everything). Cached until the wiki changes."""
        vault = self.vault
        f = vault.wiki / "index.jsonl"
        key = (str(vault.root), f.stat().st_mtime_ns if f.exists() else 0)
        if key in _GRAPH_CACHE:
            return _GRAPH_CACHE[key]
        w = {**DEFAULT_CONFIG["graph_weights"], **(vault.config().get("graph_weights") or {})}
        pages = {pg["title"]: pg for pg in vault.page_meta_all() if pg["title"].lower() not in SPECIAL
                 and pg["meta"].get("type") not in ("topic", "output", "index", "log", "lint", "timeline")}
        low = {t_.lower(): t_ for t_ in pages}
        adj = {t_: {} for t_ in pages}

        def add(a, b, kind, weight):
            if a in adj and b in adj and a != b and weight > adj[a].get(b, ("", 0))[1]:
                adj[a][b] = (kind, weight)
        for t_, pg in pages.items():
            for r in page_relations(pg["meta"]):
                b = low.get(str(r["to"]).lower())
                if b:
                    add(t_, b, r["type"], float(w.get(r["type"], 0.5)))
                    add(b, t_, "← " + r["type"], float(w.get(r["type"], 0.5)) * 0.8)
            for l in links_in(FN_DEF.sub("", pg["body"])):
                b = low.get(clean_title(l).lower())
                if b:
                    add(t_, b, "link", float(w.get("link", 0.4)))
                    add(b, t_, "backlink", float(w.get("backlink", 0.3)))
        out = {a: sorted(((b, k, wt) for b, (k, wt) in nb.items()), key=lambda x: -x[2]) for a, nb in adj.items()}
        _GRAPH_CACHE.clear()
        _GRAPH_CACHE[key] = out
        return out

    def graph_expand(self, ranked, n, topic=None, explain=None):
        """Add the typed neighbours of the top-ranked pages, merged with the ranking by weighted RRF. Seeds keep their
        place; a neighbour of several seeds, or one linked by 'defines'/'supports', rises. `explain` gets {page: why}."""
        vault = self.vault
        cfg = vault.config()
        if str(cfg.get("graph_expand", True)).lower() in ("false", "0", "off", "none") or not ranked:
            return ranked[:n]
        g = self.link_graph()
        allowed = None
        if topic:
            allowed = {pg["title"] for pg in vault.page_meta_all() if topic.lower() in [str(x).lower() for x in (pg["meta"].get("topics") or [])]}
        score, why = {}, {}
        seeds = ranked[:max(3, n // 2)]
        for i, s in enumerate(seeds):
            for b, kind, wt in g.get(s, [])[:12]:
                if b in ranked[:n] or (allowed is not None and b not in allowed):
                    continue
                sc = wt / (i + 1)
                score[b] = score.get(b, 0.0) + sc
                if sc >= why.get(b, ("", 0))[1]:
                    why[b] = (f"{kind} ← [[{s}]]" if not kind.startswith("←") else f"[[{s}]] {kind[2:]} →", sc)
        graph_list = [b for b, _ in sorted(score.items(), key=lambda kv: -kv[1])]
        if not graph_list:
            return ranked[:n]
        gw = float(cfg.get("graph_weight", 0.6))
        keep = ranked[:max(2, n // 3)]                         # the best search hits keep their places at the top
        fused = {}
        for i, x in enumerate(ranked):
            fused[x] = fused.get(x, 0.0) + 1.0 / (60 + i + 1)
        for i, x in enumerate(graph_list):
            fused[x] = fused.get(x, 0.0) + gw * min(score[x], 1.0) / (60 + i + 1)
        out = keep + [x for x, _ in sorted(fused.items(), key=lambda kv: -kv[1]) if x not in keep]
        out = out[:n]
        if explain is not None:
            explain.update({b: why[b][0] for b in out if b in why and b not in ranked[:n]})
        return out

    def keyword_hits(self, question, n=8, topic=None, explain=None, graph=True):
        """Titles of the pages most relevant to a question: BM25 over the local search index, fused with
        meaning-based (embedding) matches when an embed_model is set, then their link neighbours (graph_expand).
        Falls back to a plain scan."""
        vault = self.vault
        out = [x for x in self._search_hits(question, (max(n, 12) if graph else n) + 3, topic) if x.lower() not in SPECIAL]
        return self.graph_expand(out, n, topic, explain) if graph else out[:n]

    def _search_hits(self, question, n=8, topic=None):
        vault = self.vault
        cfg = vault.config()
        if cfg.get("search_index", True) and SearchIndex.available():
            try:
                idx = SearchIndex(vault)
                lexical = [r["title"] for r in idx.search(question, n=max(n * 2, 20), topic=topic)]
            except Exception as e:                 # a broken index must never break a query
                print(f"warning: search index unavailable ({e}); using a plain scan", file=sys.stderr)
                return self._scan_hits(question, n, topic)
            if cfg.get("embed_model"):
                try:
                    semantic = [t for t, _ in idx.semantic(question, n=max(n * 2, 20), topic=topic)]
                    fused = rrf([lexical, semantic])[:n]
                    for t in semantic[:max(2, n // 3)]:   # the closest meanings always make the cut, even when
                        if t not in fused:                 # many weak keyword matches crowd the fused list
                            fused.insert(min(len(fused), 2), t)
                    return fused[:n]
                except Exception as e:             # embedding server down / misconfigured: keywords only
                    key = f"{vault.root}:{e}"
                    if key not in _EMBED_WARNED:
                        _EMBED_WARNED.add(key)
                        print(f"warning: meaning-based search unavailable ({e}); using keywords only", file=sys.stderr)
            return lexical[:n]
        return self._scan_hits(question, n, topic)

    def neighbourhood_text(self, text, hidden=(), public=False, n=8):
        """For the ingest planner: the existing pages closest to a new source, with what they link to — so it reuses
        an existing page instead of creating a near-duplicate. Empty when the wiki is small."""
        vault = self.vault
        if len(vault.pages()) < 15:
            return ""
        hidden = set(hidden or ())
        hits = [h for h in self.keyword_hits(text, n=n, graph=False) if h not in hidden]
        if not hits:
            return ""
        g = self.link_graph()
        summ = {pg["title"]: str(pg["meta"].get("summary") or "") for pg in vault.page_meta_all()}
        lines = ["CLOSEST EXISTING PAGES and what they connect to (reuse these exact titles when the source is about the same thing):"]
        for h in hits:
            lines.append(f"- [[{h}]] — {summ.get(h, '')[:140]}")
            nb = [f"{k} [[{b}]]" for b, k, _ in g.get(h, [])[:5] if b not in hidden]
            if nb:
                lines.append("    links: " + "; ".join(nb))
        return "\n".join(lines) + "\n\nFULL CATALOG:\n"

    def _scan_hits(self, question, n=8, topic=None):
        vault = self.vault
        q = set(tokens(question))
        if not q:
            return []
        scored = []
        for pg in vault.page_meta_all():
            if topic and topic.lower() not in [str(t).lower() for t in (pg["meta"].get("topics") or [])]:
                continue
            title_t = tokens(pg["title"])
            body_t = tokens(pg["body"])
            bag = {}
            for w in body_t:
                bag[w] = bag.get(w, 0) + 1
            s = sum(6 for w in title_t if w in q) + sum(min(bag.get(w, 0), 5) for w in q)
            s += sum(3 for w in tokens(str(pg["meta"].get("summary", ""))) if w in q)
            if s:
                scored.append((s, pg["title"]))
        scored.sort(reverse=True)
        return [t for _, t in scored[:n]]


# ── function API: each call builds the service and runs the method ──

def link_graph(vault, *args, **kwargs):
    """{title: [(neighbour, kind, weight)]} — typed relations (both directions), wikilinks and backlinks between (Same as Retrieval(vault).link_graph.)"""
    return Retrieval(vault).link_graph(*args, **kwargs)


def graph_expand(vault, *args, **kwargs):
    """Add the typed neighbours of the top-ranked pages, merged with the ranking by weighted RRF. Seeds keep their (Same as Retrieval(vault).graph_expand.)"""
    return Retrieval(vault).graph_expand(*args, **kwargs)


def keyword_hits(vault, *args, **kwargs):
    """Titles of the pages most relevant to a question: BM25 over the local search index, fused with (Same as Retrieval(vault).keyword_hits.)"""
    return Retrieval(vault).keyword_hits(*args, **kwargs)


def _search_hits(vault, *args, **kwargs):
    """See Retrieval._search_hits. (Same as Retrieval(vault)._search_hits.)"""
    return Retrieval(vault)._search_hits(*args, **kwargs)


def neighbourhood_text(vault, *args, **kwargs):
    """For the ingest planner: the existing pages closest to a new source, with what they link to — so it reuses (Same as Retrieval(vault).neighbourhood_text.)"""
    return Retrieval(vault).neighbourhood_text(*args, **kwargs)


def _scan_hits(vault, *args, **kwargs):
    """See Retrieval._scan_hits. (Same as Retrieval(vault)._scan_hits.)"""
    return Retrieval(vault)._scan_hits(*args, **kwargs)
