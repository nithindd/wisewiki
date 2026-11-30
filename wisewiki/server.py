"""wisewiki.server: The local web server for the viewer and chat threads."""

import base64
import datetime as dt
import json
import os
import re
import shutil
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .config import CLIP_PAGE, LAUNCHER, SEARCH_PROVIDERS, TEXT_EXT, TYPE_DIRS, VIEWER
from .util import clean_title, links_in, parse_frontmatter, resolve_ref, today
from .llm import LLM, LLMError, PROVIDER_TEMPLATES, TASKS, providers
from .metering import budget_status, page_usage, search_usage, usage_csv, usage_summary
from .routing import PROFILES, describe_route, list_models, profile_routing, test_provider
from .settings import (
    add_provider, provider_listing, remove_provider, save_config, save_secret, update_provider,
    use_local_provider
)
from .jobs import JOBS, JOB_STOPS, WRITE_LOCK, parse_duration, start_job
from .relations import decide_proposal, list_proposals, page_relations, relation_types
from .search import SearchIndex
from .quality import citation_stats, contradicted_titles, page_confidence
from .timeline import all_events
from .hooks import HOOK_EVENTS, hooks_status
from .revisions import revisions_of
from .web import refresh_source, save_clip
from .topic_ops import (
    delete_topic, empty_trash, list_trash, move_topic, plan_topic_delete, rename_topic, restore_trash,
    topic_members, topics, untag_topic
)
from .answering import query, save_answer
from .ingestion import ingest, list_runs, undo_run
from .importer import import_sources
from .evaluation import eval_add, eval_remove, eval_set, run_eval
from .inbox import _inbox_files, inbox_and_ingest
from .outputs import make_output, stale_outputs
from .retraction import retract
from .web_research import research, search_status
from .deep import deep_research
from .linting import apply_lint_fixes, lint
from .scaffold import init_vault


# ───────────────────────────── chat threads (activity history) ─────────────────────────────
# Every ask / add-knowledge / health check is an item in a chat thread, stored per notebook in
# <notebook>/.wisewiki/threads/<id>.json, so the viewer can show what was done, when, and how it ended.

THREAD_LOCK = threading.Lock()


def _lost(item):
    """A 'running' item whose job this server process does not know: it was cut off by a restart.
    (A brand-new item may not have its job id yet, so give it a moment.)"""
    if item.get("job"):
        return item["job"] not in JOBS
    return time.time() - float(item.get("started") or 0) > 30


class Threads:
    def __init__(self, vault):
        self.vault = vault
        self.dir = vault.root / ".wisewiki" / "threads"

    def _path(self, tid):
        if not re.match(r"^t-[0-9a-z-]{4,40}$", str(tid)):
            raise ValueError("bad thread id")
        return self.dir / f"{tid}.json"

    def get(self, tid):
        f = self._path(tid)
        if not f.exists():
            raise ValueError("no such thread")
        th = json.loads(f.read_text("utf8"))
        for it in th["items"]:                      # a job that was running when the server stopped
            if it.get("status") == "running" and _lost(it):
                it["status"] = "interrupted"
        return th

    def save(self, th):
        self.dir.mkdir(parents=True, exist_ok=True)
        th["updated"] = time.time()
        f = self._path(th["id"])
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(th, ensure_ascii=False, indent=1), "utf8")
        tmp.replace(f)

    def create(self, title):
        with THREAD_LOCK:
            tid = f"t-{int(time.time() * 1000):x}-{os.urandom(2).hex()}"
            th = {"id": tid, "title": re.sub(r"\s+", " ", str(title or "New chat")).strip()[:90] or "New chat",
                  "created": time.time(), "updated": time.time(), "items": []}
            self.save(th)
            return th

    def listing(self, limit=300):
        out = []
        if not self.dir.exists():
            return out
        for f in sorted(self.dir.glob("t-*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[:limit]:
            try:
                th = json.loads(f.read_text("utf8"))
            except Exception:
                continue
            items = th.get("items") or []
            last = items[-1] if items else {}
            status = last.get("status", "")
            if status == "running" and _lost(last):
                status = "interrupted"
            out.append({"id": th["id"], "title": th.get("title", ""), "updated": th.get("updated"), "count": len(items),
                        "kinds": sorted({i.get("kind") for i in items}), "status": status,
                        "running": any(i.get("status") == "running" and not _lost(i) for i in items)})
        return out

    def add_item(self, tid, kind, inp):
        with THREAD_LOCK:
            th = self.get(tid)
            item = {"id": f"i-{int(time.time() * 1000):x}-{len(th['items'])}", "kind": kind, "input": inp,
                    "status": "running", "started": time.time()}
            th["items"].append(item)
            self.save(th)
            return item

    def set_item(self, tid, iid, **fields):
        with THREAD_LOCK:
            th = self.get(tid)
            for it in th["items"]:
                if it["id"] == iid:
                    it.update(fields)
            self.save(th)

    def finish(self, tid, iid):
        """on_finish hook for start_job: copy the job's outcome and log into the thread item."""
        def done(job):
            res = job.get("result")
            if isinstance(res, list):                # ingest returns one result per source
                res = {"sources": res}
            self.set_item(tid, iid, status=job["status"], job=job["id"], finished=job.get("finished", time.time()),
                          result=res, error=job.get("error"), log=job["log"][-400:])
        return done

    def context(self, tid, before=None, turns=3):
        """Earlier questions and answers of a thread, for follow-up questions."""
        th = self.get(tid)
        qa = [it for it in th["items"] if it["kind"] == "ask" and it.get("status") == "done" and it["id"] != before]
        return "\n\n".join(f"Q: {it['input'].get('question', '')}\nA: {str((it.get('result') or {}).get('answer', ''))[:1200]}"
                           for it in qa[-turns:])

    def rename(self, tid, title):
        with THREAD_LOCK:
            th = self.get(tid)
            th["title"] = re.sub(r"\s+", " ", str(title)).strip()[:90] or th["title"]
            self.save(th)

    def delete(self, tid):
        with THREAD_LOCK:
            f = self._path(tid)
            if f.exists():
                f.unlink()


CLIENT_GONE = (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)


class QuietHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that does not print a traceback when a browser hangs up mid-request."""
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], CLIENT_GONE):
            return
        super().handle_error(request, client_address)


def make_handler(vault, port, library=None):
    ST = {"vault": vault, "library": library}   # the active notebook can change while serving
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}

    def safe(rel):
        vault = ST["vault"]
        p = (vault.root / unquote(rel).lstrip("/")).resolve()
        p.relative_to(vault.root)  # raises if outside
        if any(part.startswith(".") for part in p.relative_to(vault.root).parts):
            raise ValueError("hidden path")
        return p

    def tree():
        vault = ST["vault"]
        out = []
        for base in (vault.wiki, vault.raw):
            if not base.exists():
                continue
            for p in sorted(base.rglob("*")):
                rel = p.relative_to(vault.root)
                if any(part.startswith(".") for part in rel.parts):
                    continue
                item = {"path": rel.as_posix(), "dir": p.is_dir()}
                if p.is_file():
                    item["mtime"] = p.stat().st_mtime
                    if p.suffix == ".md" and base == vault.wiki:
                        meta, _ = parse_frontmatter(p.read_text("utf8", errors="replace")[:3000])
                        item["type"] = meta.get("type", "")
                        item["summary"] = meta.get("summary", "")
                out.append(item)
        return out

    def graph():
        vault = ST["vault"]
        pages = vault.pages()
        nodes, edges = [], []
        contra = contradicted_titles(vault.page_meta_all())
        stale = int(vault.config().get("stale_days") or 0)
        outdated = {x[0] for x in stale_outputs(vault)}
        usage_ = page_usage(vault)
        for key, p in pages.items():
            meta, body = vault.read_page(p)
            conf, why = page_confidence(meta, body, p.stem.lower() in contra, stale)
            cs = citation_stats(body) if meta.get("type") in ("entity", "concept") else None
            nodes.append({"confidence": conf, "confidence_why": why, "outdated": p.stem in outdated,
                          "used": usage_.get(p.stem, {}).get("read", 0), "cited_n": usage_.get(p.stem, {}).get("cited", 0),
                          "citations": f"{cs['cited']}/{cs['claims']}" if cs and cs["claims"] else "","id": p.stem, "path": p.relative_to(vault.root).as_posix(), "type": meta.get("type", "other"),
                          "summary": meta.get("summary", ""), "raw": meta.get("raw", ""),
                          "url": meta.get("url", ""), "topics": meta.get("topics") or ([meta["topic"]] if meta.get("topic") else [])})
            typed = {}
            for r in page_relations(meta):
                tgt = pages.get(str(r["to"]).lower())
                if tgt:
                    typed[tgt.stem.lower()] = r["type"]
                    edges.append({"source": p.stem, "target": tgt.stem, "missing": False, "type": r["type"],
                                  "confidence": r.get("confidence", ""), "evidence": r.get("evidence", "")})
            for l in set(x.lower() for x in links_in(body)):
                tgt = pages.get(l)
                if tgt and l in typed:                 # the typed edge already says more
                    continue
                edges.append({"source": p.stem, "target": tgt.stem if tgt else l, "missing": tgt is None})
        return {"nodes": nodes, "edges": edges, "relation_types": relation_types(vault.config())}

    def search(q):
        vault = ST["vault"]
        if vault.config().get("search_index", True) and SearchIndex.available():
            try:
                return SearchIndex(vault).search(q, n=40, kinds=("page", "raw"), mode="and", snippets=True)
            except Exception as e:
                print(f"warning: search index unavailable ({e}); using a plain scan", file=sys.stderr)
        terms = [t for t in re.findall(r"\w+", q.lower()) if len(t) > 1]
        if not terms:
            return []
        res = []
        for base in (vault.wiki, vault.raw):
            for p in base.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in TEXT_EXT:
                    continue
                try:
                    text = p.read_text("utf8", errors="replace")
                except Exception:
                    continue
                low = text.lower()
                score = sum(low.count(t) for t in terms) + sum(8 for t in terms if t in p.stem.lower())
                if score and all(t in low or t in p.stem.lower() for t in terms):
                    i = max(0, low.find(terms[0]) - 80)
                    snip = re.sub(r"\s+", " ", text[i:i + 240])
                    res.append({"path": p.relative_to(vault.root).as_posix(), "title": p.stem, "score": score, "snippet": snip})
        res.sort(key=lambda r: -r["score"])
        return res[:40]

    def version():
        vault = ST["vault"]
        m, n = 0.0, 0
        for base in (vault.wiki, vault.raw):
            for p in base.rglob("*"):
                if p.is_file():
                    n += 1
                    m = max(m, p.stat().st_mtime)
        return f"{n}-{m}"

    class H(BaseHTTPRequestHandler):
        server_version = "wisewiki/1.0"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf8")
            elif isinstance(body, str):
                body = body.encode("utf8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            try:
                self.end_headers()
                self.wfile.write(body)
            except CLIENT_GONE:
                # the browser closed the tab/window or gave up before the reply was written (WinError 10053/10054,
                # broken pipe). Whatever the request did has already happened; there is just no one to tell.
                self.close_connection = True

        def _thread_item(self, d, kind, inp, title):
            """Attach a job to a chat thread: d["thread"] = an id, "new", or absent (no history, e.g. scripts).
            Returns (thread_id, item_id, on_finish hook)."""
            tid = d.get("thread")
            if not tid:
                return None, None, None
            T = Threads(ST["vault"])
            if tid == "new":
                tid = T.create(title)["id"]
            item = T.add_item(tid, kind, inp)
            return tid, item["id"], T.finish(tid, item["id"])

        def _started(self, th, item, jid, vault=None):
            if th:
                T = Threads(vault or ST["vault"])
                cur = next((x for x in T.get(th)["items"] if x["id"] == item), {})
                if cur.get("status") == "running":     # (a very fast job may already have finished)
                    T.set_item(th, item, job=jid)
            return {"job": jid, "thread": th, "item": item}

        def _guard(self):
            if self.headers.get("Host", "") not in allowed_hosts:
                self._send(403, {"error": "forbidden host"})
                return False
            if self.command in ("POST", "PUT"):
                # CSRF: a web page can fire a "simple" cross-site POST at localhost. Writes must be JSON
                # (which forces a CORS preflight we never answer) and, when the browser says where the
                # request came from, it must be this app.
                origin = self.headers.get("Origin")
                if origin and urlparse(origin).netloc not in allowed_hosts:
                    self._send(403, {"error": "cross-origin request refused"})
                    return False
                if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                    self._send(415, {"error": "JSON required"})
                    return False
            return True

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            return json.loads(raw.decode("utf8") or "{}")

        def _notebook_vault(self, key):
            lib = ST["library"]
            if not lib:
                raise ValueError("notebooks are off (the server was started with --vault)")
            slug = lib.resolve(key)
            if lib.data()["notebooks"][slug].get("archived"):
                raise ValueError("that notebook is archived — restore it first")
            v = lib.vault(slug)
            if not v.exists():
                init_vault(v.root, sample=False)
            return v

        def do_GET(self):
            if not self._guard():
                return
            vault = ST["vault"]
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if q.get("notebook") and u.path == "/api/topics":
                try:
                    vault = self._notebook_vault(q["notebook"])
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
            try:
                if u.path in ("/", "/index.html"):
                    return self._send(200, VIEWER.read_bytes(), "text/html; charset=utf-8")
                if u.path in ("/clip", "/clip.html"):
                    return self._send(200, CLIP_PAGE.read_bytes(), "text/html; charset=utf-8")
                if u.path == "/api/topics":
                    return self._send(200, topics(vault))
                if u.path == "/api/tree":
                    lib = ST["library"]
                    name = (lib.data()["notebooks"].get(vault.notebook, {}).get("name") if lib and vault.notebook else None) or vault.root.name
                    return self._send(200, {"vault": name, "notebook": vault.notebook, "items": tree()})
                if u.path == "/api/file":
                    p = safe(q["path"])
                    return self._send(200, {"path": q["path"], "content": p.read_text("utf8", errors="replace"),
                                            "mtime": p.stat().st_mtime})
                if u.path == "/api/inbox":
                    return self._send(200, {"files": [f.relative_to(vault.root / "inbox").as_posix() for f in _inbox_files(vault.root)],
                                            "path": str(vault.root / "inbox")})
                if u.path == "/api/revisions":
                    return self._send(200, {"revisions": revisions_of(vault, q.get("path", ""))})
                if u.path == "/api/eval":
                    d_ = vault.root / ".wisewiki" / "eval-runs"
                    runs = []
                    for f in sorted(d_.glob("*.json"), reverse=True)[:10] if d_.is_dir() else []:
                        try:
                            r = json.loads(f.read_text("utf8"))
                            runs.append({k: r.get(k) for k in ("id", "at", "metrics", "settings", "delta")})
                        except ValueError:
                            continue
                    return self._send(200, {"set": eval_set(vault), "runs": runs})
                if u.path == "/api/hooks":
                    return self._send(200, {"hooks": hooks_status(vault), "events": list(HOOK_EVENTS),
                                            "folder": str(vault.root / ".wisewiki" / "hooks")})
                if u.path == "/api/resolve-ref":
                    v_, p_ = resolve_ref(vault, q.get("ref", ""))
                    if not p_:
                        return self._send(404, {"error": "no such page"})
                    return self._send(200, {"slug": v_.notebook, "path": p_.relative_to(v_.root).as_posix(),
                                            "same": v_.root == vault.root,
                                            "name": (ST["library"].data()["notebooks"].get(v_.notebook) or {}).get("name", "") if ST["library"] else ""})
                if u.path == "/api/retract-plan":
                    try:
                        return self._send(200, retract(vault, q.get("source", ""), apply=False))
                    except ValueError as e:
                        return self._send(404, {"error": str(e)})
                if u.path == "/api/timeline":
                    topic = q.get("topic") or ""
                    ev = all_events(vault, topic or None)
                    return self._send(200, {"events": ev, "topic": topic,
                                            "topics": sorted({x for e in all_events(vault) for x in e["topics"]}, key=str.lower)})
                if u.path == "/api/graph":
                    return self._send(200, graph())
                if u.path == "/api/search":
                    return self._send(200, search(q.get("q", "")))
                if u.path == "/api/version":
                    return self._send(200, {"v": version()})
                if u.path == "/api/threads":
                    return self._send(200, {"threads": Threads(vault).listing()})
                if u.path == "/api/proposals":
                    return self._send(200, {"proposals": list_proposals(vault, q.get("status", "queued")),
                                            "types": relation_types(vault.config()), "mode": vault.config().get("relations", "auto")})
                if u.path == "/api/runs":
                    if q.get("id"):
                        f = vault.root / ".wisewiki" / "runs" / f"{q['id']}.json"
                        if not re.match(r"^run-[\w-]+$", q["id"]) or not f.exists():
                            return self._send(404, {"error": "no such run"})
                        return self._send(200, json.loads(f.read_text("utf8")))
                    return self._send(200, {"runs": list_runs(vault)})
                if u.path == "/api/thread":
                    try:
                        return self._send(200, Threads(vault).get(q.get("id", "")))
                    except ValueError as e:
                        return self._send(404, {"error": str(e)})
                if u.path == "/api/job":
                    j = JOBS.get(q.get("id", ""))
                    return self._send(200 if j else 404, j or {"error": "no such job"})
                if u.path == "/api/status":
                    cfg = vault.config()
                    provs = providers(cfg, vault)
                    ok, info = LLM(provs["local"]).ping()
                    plist = provider_listing(vault)
                    routing = {t: (cfg.get("routing") or {}).get(t, "local") for t in TASKS}
                    profile = cfg.get("profile") or "custom"
                    names = list(PROFILES) + [n for n in (cfg.get("profiles") or {}) if n not in PROFILES]
                    profs = [{"name": n, "help": PROFILES.get(n, "Your profile from wisewiki.json → \"profiles\"."),
                              "routing": {t: describe_route(v) for t, v in profile_routing(cfg, n).items()}} for n in names]
                    return self._send(200, {"backend": cfg["backend"], "model": cfg["model"], "base_url": cfg["base_url"],
                                            "llm_ok": ok, "llm_info": info, "providers": plist, "routing": routing,
                                            "profile": profile, "profiles": profs, "cloud_provider": vault.config().get("cloud_provider") or "",
                                            "search": {k: cfg.get(k) for k in ("embed_model", "embed_provider", "ocr", "ocr_provider", "ocr_min_confidence", "ocr_lang", "relations",
                                                                              "vision_provider", "describe_images", "describe_max_images")}
                                                      | {"vectors": SearchIndex(vault).vector_count() if SearchIndex.available() else 0,
                                                         "tesseract": bool(shutil.which(cfg.get("tesseract_cmd") or "tesseract"))},
                                            "mcp": {"python": sys.executable, "script": str(LAUNCHER) if LAUNCHER.exists() else "",
                                                    "args": [str(LAUNCHER)] if LAUNCHER.exists() else ["-m", "wisewiki"],
                                                    "notebook": vault.notebook or ""},
                                            "eval": {"questions": len(eval_set(vault)), "graph_expand": str(cfg.get("graph_expand", True)).lower() not in ("false", "0", "off", "none"),
                                                     "answers": page_usage(vault)["_answers"]},
                                            "hooks": {"scripts": hooks_status(vault), "folder": str(vault.root / ".wisewiki" / "hooks"),
                                                      "events": list(HOOK_EVENTS)},
                                            "research": search_status(vault) | {k: cfg.get(k) for k in ("searxng_url", "research_results", "research_min_chars",
                                                                                                        "research_allow", "research_block", "deep_max_sources",
                                                                                                        "deep_max_usd", "deep_workers")}
                                                        | {"has_key": {n: bool(sp["key_env"] and (os.environ.get(sp["key_env"]) or vault.secrets().get(sp["key_env"])))
                                                                       for n, sp in SEARCH_PROVIDERS.items()}},
                                            "active_routing": {t: describe_route(v) for t, v in profile_routing(cfg).items()},
                                            "max_cloud_usd_per_run": cfg.get("max_cloud_usd_per_run") or 0,
                                            "fallback_to_local": cfg.get("fallback_to_local", True),
                                            "local_window": int(cfg["max_source_chars"]),
                                            "budget": budget_status(vault, cfg),
                                            "search_limits": search_usage(vault, cfg),
                                            "private_topics": cfg.get("private_topics") or [],
                                            "pending": [p.relative_to(vault.root).as_posix() for p in vault.pending_raws()]})
                if u.path == "/api/notebooks":
                    lib = ST["library"]
                    if not lib:
                        return self._send(200, {"enabled": False, "notebooks": [], "active": None, "vault": str(vault.root),
                                                "reason": "the server was started with --vault (or the WISEWIKI_VAULT environment "
                                                          "variable is set), which opens one folder without the notebook library"})
                    try:
                        listing = lib.listing()
                    except Exception as e:
                        return self._send(200, {"enabled": True, "active": vault.notebook, "notebooks": [], "home": str(lib.home),
                                                "error": f"could not read the notebook list: {e}"})
                    return self._send(200, {"enabled": True, "active": vault.notebook, "notebooks": listing, "home": str(lib.home)})
                if u.path == "/api/topic-plan":
                    try:
                        return self._send(200, plan_topic_delete(vault, q.get("topic", "")))
                    except ValueError as e:
                        return self._send(404, {"error": str(e)})
                if u.path == "/api/trash":
                    return self._send(200, list_trash(vault))
                if u.path == "/api/usage":
                    period = q.get("period", "month")
                    if period not in ("day", "week", "month", "30d", "all"):
                        return self._send(400, {"error": "bad period"})
                    return self._send(200, usage_summary(vault, period))
                if u.path == "/api/usage.csv":
                    body = usage_csv(vault, q.get("period", "all")).encode("utf8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="wisewiki-usage-{today()}.csv"')
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if u.path == "/api/providers":
                    return self._send(200, {"providers": provider_listing(vault),
                                            "templates": [{"id": k, **{kk: vv for kk, vv in v.items()}} for k, v in PROVIDER_TEMPLATES.items()]})
                if u.path == "/api/models":
                    provs = providers(vault.config(), vault)
                    name = q.get("provider", "local")
                    if name not in provs:
                        return self._send(404, {"error": "unknown provider"})
                    try:
                        return self._send(200, {"provider": name, "models": list_models(provs[name])})
                    except LLMError as e:
                        return self._send(200, {"provider": name, "models": [], "error": str(e)})
                if u.path.startswith("/vault/"):
                    p = safe(u.path[len("/vault/"):])
                    import mimetypes
                    ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                    if ctype in ("text/html", "image/svg+xml", "application/xhtml+xml"):
                        ctype = "text/plain; charset=utf-8"  # never execute vault content
                    return self._send(200, p.read_bytes(), ctype)
                return self._send(404, {"error": "not found"})
            except (KeyError, ValueError, FileNotFoundError, IsADirectoryError) as e:
                return self._send(404, {"error": str(e)})

        def do_PUT(self):
            if not self._guard():
                return
            vault = ST["vault"]
            u = urlparse(self.path)
            if u.path != "/api/file":
                return self._send(404, {"error": "not found"})
            try:
                d = self._body()
                p = safe(d["path"])
                if p.suffix != ".md":
                    return self._send(400, {"error": "only .md files can be edited"})
                with WRITE_LOCK:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(d["content"], "utf8")
                    if p.is_relative_to(vault.wiki) and p.stem.lower() != "index":
                        vault.rebuild_index()
                return self._send(200, {"ok": True, "mtime": p.stat().st_mtime})
            except Exception as e:
                return self._send(400, {"error": str(e)})

        def do_POST(self):
            if not self._guard():
                return
            vault = ST["vault"]
            u = urlparse(self.path)
            try:
                d = self._body()
            except Exception:
                return self._send(400, {"error": "bad json"})
            if d.get("notebook") and u.path in ("/api/clip", "/api/ingest"):      # the clipper can file into any notebook
                try:
                    vault = self._notebook_vault(d["notebook"])
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
            if u.path == "/api/ingest":
                paths = [vault.root / p for p in d.get("paths", [])]
                if d.get("all"):
                    paths = vault.pending_raws()
                for p in paths:
                    safe(p.relative_to(vault.root).as_posix())
                urls = [x.strip() for x in d.get("urls", []) if re.match(r"^https?://\S+$", x.strip())]
                topic = (d.get("topic") or "").strip() or None
                provider = d.get("provider") or None

                def run(log):
                    results = []
                    for x in list(paths) + urls:
                        try:
                            results.append(ingest(vault, str(x) if isinstance(x, str) else x, log, topic, provider))
                        except (SystemExit, LLMError) as e:
                            log(f"✗ {x}: {e}")
                            results.append({"failed": str(x if isinstance(x, str) else x.relative_to(vault.root).as_posix()), "error": str(e)})
                    if not paths and not urls:
                        log("nothing to ingest")
                    return results
                names = [p.relative_to(vault.root).as_posix() for p in paths] + urls
                th, item, hook = self._thread_item(d, "ingest", {"files": names, "topic": topic or "", "provider": provider or ""},
                                                   "Add " + (Path(names[0]).name if len(names) == 1 else f"{len(names)} sources") if names else "Add sources")
                return self._send(200, self._started(th, item, start_job("ingest", run, hook)))
            if u.path == "/api/query":
                question = (d.get("question") or "").strip()
                if not question:
                    return self._send(400, {"error": "empty question"})
                th, item, hook = self._thread_item(d, "ask", {"question": question, "topic": d.get("topic") or "", "save": bool(d.get("save")),
                                                              "provider": d.get("provider") or ""}, question)
                ctx = Threads(vault).context(th, before=item) if th else None
                return self._send(200, self._started(th, item, start_job("query", lambda log: query(
                    vault, question, bool(d.get("save")), log, d.get("topic") or None, d.get("provider") or None, context=ctx), hook)))
            if u.path == "/api/output":
                kind = str(d.get("kind") or "").strip().lower()
                frm = d.get("from") or ""
                frm = [x.strip() for x in (frm.split(",") if isinstance(frm, str) else frm) if str(x).strip()]
                target = vault
                if d.get("to"):
                    if not ST["library"]:
                        return self._send(400, {"error": "--to needs the notebook library"})
                    try:
                        target = ST["library"].vault(d["to"])
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                inp = {"kind": kind, "subject": d.get("subject") or "", "topic": d.get("topic") or "", "rebuild": d.get("rebuild") or "",
                       "from": frm, "to": d.get("to") or ""}
                label = (f"Rebuild: {d['rebuild']}" if d.get("rebuild") else f"{kind.capitalize()}: {inp['subject'] or inp['topic']}")[:60]
                th, item, hook = self._thread_item(d, "output", inp, label)
                return self._send(200, self._started(th, item, start_job("output", lambda log: {**make_output(
                    target, kind, inp["subject"], inp["topic"] or None, log=log, rebuild=inp["rebuild"] or None, from_notebooks=frm or None),
                    "notebook": ({"slug": target.notebook, "name": ST["library"].data()["notebooks"][target.notebook]["name"]}
                                 if target is not vault and ST["library"] else None)}, hook)))
            if u.path == "/api/refresh":
                raw = str(d.get("path") or "")
                safe(raw)
                th, item, hook = self._thread_item(d, "refresh", {"path": raw, "ingest": bool(d.get("ingest"))}, "Check for a newer version")

                def run_refresh(log):
                    r = refresh_source(vault, raw, log)
                    if r["status"] == "changed" and d.get("ingest"):
                        r["ingested"] = ingest(vault, vault.root / r["path"], log)
                    return r
                return self._send(200, self._started(th, item, start_job("refresh", run_refresh, hook)))
            if u.path == "/api/import":
                kind = str(d.get("kind") or "")
                inp = {k: d.get(k) or "" for k in ("kind", "target", "path", "glob", "rev", "match", "limit", "from", "to", "topic")}
                th, item, hook = self._thread_item(d, "research", {"query": f"{kind}: {inp['target']}", "import": kind, **inp},
                                                   f"Import ({kind}): {str(inp['target'])[:50]}")
                return self._send(200, self._started(th, item, start_job("import", lambda log: import_sources(
                    vault, kind, inp["target"], inp["path"] or None, inp["glob"] or None, inp["rev"] or None, inp["match"] or None,
                    inp["limit"] or None, inp["from"] or None, inp["to"] or None, inp["topic"] or None, log), hook, lock=False)))
            if u.path == "/api/eval":
                act = d.get("action")
                try:
                    if act == "add":
                        with WRITE_LOCK:
                            return self._send(200, eval_add(vault, d.get("q") or "", d.get("expect") or []))
                    if act == "remove":
                        with WRITE_LOCK:
                            return self._send(200, {"total": eval_remove(vault, d.get("q") or "")})
                    if act == "run":
                        if not eval_set(vault):
                            raise ValueError("no test questions yet — use ＋ Test question under a good answer, or wisewiki.py eval add")
                        th, item, hook = self._thread_item(d, "eval", {"answer": bool(d.get("answer"))},
                                                           "Quality check" + (" with answers" if d.get("answer") else ""))
                        return self._send(200, self._started(th, item, start_job("eval", lambda log: run_eval(vault, d.get("k"), bool(d.get("answer")), log), hook)))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(400, {"error": "unknown action"})
            if u.path == "/api/inbox":
                topic = (d.get("topic") or "").strip() or None
                th, item, hook = self._thread_item(d, "ingest", {"files": ["inbox/"], "topic": topic or "", "provider": ""}, "Add the inbox")
                return self._send(200, self._started(th, item, start_job("ingest", lambda log: inbox_and_ingest(vault, log, topic, settle=1.0), hook)))
            if u.path == "/api/retract":
                try:
                    with WRITE_LOCK:
                        return self._send(200, retract(vault, d.get("source") or "", apply=bool(d.get("apply")), log=lambda *a: None))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
            if u.path == "/api/job-stop":
                ev = JOB_STOPS.get(str(d.get("job") or ""))
                if not ev:
                    return self._send(404, {"error": "that job is not running or cannot be stopped"})
                ev.set()
                return self._send(200, {"ok": True})
            if u.path == "/api/research" and (d.get("deep") or d.get("rounds") or d.get("min_time") or d.get("compile") or d.get("resume")
                                              or d.get("new_notebook") or d.get("thesis")):
                q = " ".join(str(d.get("query") or "").split())
                if not q and not d.get("resume"):
                    return self._send(400, {"error": "what should I research?"})
                try:
                    min_time = parse_duration(d.get("min_time"))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                target, nb = vault, None
                if d.get("new_notebook") and not d.get("resume"):
                    lib = ST["library"]
                    if not lib:
                        return self._send(400, {"error": "new notebooks need the library (start without --vault)"})
                    try:
                        nbname = str(d["new_notebook"]) if isinstance(d["new_notebook"], str) and d["new_notebook"].strip() not in ("", "1", "true") else q[:60]
                        slug = lib.create(nbname, description=f"Research notebook: {q}", template=vault)
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    target, nb = lib.vault(slug), {"slug": slug, "name": nbname}
                elif d.get("notebook") and ST["library"]:
                    target = ST["library"].vault(d["notebook"])
                    nb = {"slug": d["notebook"], "name": (ST["library"].data()["notebooks"].get(d["notebook"]) or {}).get("name", d["notebook"])}
                rid = d.get("resume") or ("deep-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex())
                inp = {"query": q, "deep": bool(d.get("deep")), "rounds": d.get("rounds") or "", "min_time": d.get("min_time") or "",
                       "compile": bool(d.get("compile")), "topic": d.get("topic") or "", "n": d.get("n") or "", "run": rid,
                       "notebook": nb, "resume": bool(d.get("resume")), "thesis": bool(d.get("thesis"))}
                th, item, hook = self._thread_item(d, "research", inp, ("Thesis: " if d.get("thesis") else "Deep research: ") + (q or rid)[:50])
                ev = threading.Event()
                jid = start_job("research", lambda log: {**deep_research(
                    target, q, deep=bool(d.get("deep")), rounds=d.get("rounds") or None, min_time=min_time, max_sources=d.get("max_sources"),
                    max_usd=d.get("max_usd"), per_round=d.get("n") or None, provider=d.get("provider") or None, file_topic=d.get("topic") or None,
                    compile=bool(d.get("compile")), log=log, stop=ev, resume=d.get("resume") or None, run_id=rid,
                    thesis=bool(d.get("thesis"))), "notebook": nb}, hook, lock=False)
                JOB_STOPS[jid] = ev
                return self._send(200, self._started(th, item, jid))
            if u.path == "/api/research":
                q = " ".join(str(d.get("query") or "").split())
                if not q:
                    return self._send(400, {"error": "what should I research?"})
                th, item, hook = self._thread_item(d, "research", {"query": q, "n": d.get("n") or "", "topic": d.get("topic") or "",
                                                                  "provider": d.get("provider") or ""}, "Research: " + q[:60])
                return self._send(200, self._started(th, item, start_job("research", lambda log: research(
                    vault, q, d.get("n"), d.get("topic") or None, d.get("provider") or None, log), hook)))
            if u.path == "/api/lint":
                th, item, hook = self._thread_item(d, "lint", {"fix": bool(d.get("fix")), "llm": bool(d.get("llm")), "provider": d.get("provider") or ""},
                                                   "Health check")
                return self._send(200, self._started(th, item, start_job("lint", lambda log: lint(
                    vault, bool(d.get("fix")), bool(d.get("llm")), log, d.get("provider") or None), hook)))
            if u.path == "/api/proposals":
                try:
                    with WRITE_LOCK:
                        done = []
                        for item in d.get("items") or [{"run": d.get("run"), "idx": d.get("idx")}]:
                            done.append(decide_proposal(vault, item["run"], int(item["idx"]), d.get("action") == "accept"))
                    return self._send(200, {"ok": True, "items": done})
                except (ValueError, TypeError, KeyError) as e:
                    return self._send(400, {"error": str(e)})
            if u.path == "/api/runs" and d.get("action") == "undo":
                try:
                    with WRITE_LOCK:
                        r = undo_run(vault, d.get("id", ""), bool(d.get("force")), log=lambda *a: None)
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                if r.get("ok") and d.get("thread"):          # show it on the chat card
                    try:
                        T = Threads(vault)
                        th = T.get(d["thread"])
                        for it in th["items"]:
                            for s in (it.get("result") or {}).get("sources") or []:
                                if s.get("run") == d["id"]:
                                    s["undone"] = {"restored": r["restored"], "removed": r["removed"], "at": time.time()}
                        T.save(th)
                    except ValueError:
                        pass
                return self._send(200, r)
            if u.path == "/api/lint-fix":
                try:
                    with WRITE_LOCK:
                        r = apply_lint_fixes(vault, d.get("ids") or "auto", log=lambda *a: None)
                        lint(vault, log=lambda *a: None)          # refresh the report after fixing
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                if d.get("thread") and d.get("item"):           # remember on the chat card what was applied
                    try:
                        T = Threads(vault)
                        it = next((x for x in T.get(d["thread"])["items"] if x["id"] == d["item"]), None)
                        if it:
                            res = it.get("result") or {}
                            T.set_item(d["thread"], it["id"], result={**res, "applied_ids": (res.get("applied_ids") or []) + r["applied"],
                                                                     "fix_runs": (res.get("fix_runs") or []) + ([r["run"]] if r["run"] else [])})
                    except Exception:
                        pass
                return self._send(200, {"ok": True, **r})
            if u.path == "/api/threads":
                act, tid = d.get("action"), d.get("id")
                try:
                    if act == "new":
                        return self._send(200, Threads(vault).create(d.get("title") or "New chat"))
                    if act == "rename":
                        Threads(vault).rename(tid, d.get("title", ""))
                        return self._send(200, {"ok": True})
                    if act == "delete":
                        Threads(vault).delete(tid)
                        return self._send(200, {"ok": True})
                    if act == "save-answer":          # file an earlier answer as a wiki page without asking again
                        T = Threads(vault)
                        th = T.get(tid)
                        it = next((x for x in th["items"] if x["id"] == d.get("item") and x["kind"] == "ask"), None)
                        if not it or it.get("status") != "done":
                            return self._send(400, {"error": "no finished answer to save"})
                        r = it.get("result") or {}
                        with WRITE_LOCK:
                            title = save_answer(vault, it["input"]["question"], r.get("answer", ""), r.get("pages") or [],
                                                it["input"].get("topic") or None, r.get("title"))
                        T.set_item(tid, it["id"], result={**r, "saved": title})
                        return self._send(200, {"ok": True, "saved": title})
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(400, {"error": "unknown action"})
            if u.path == "/api/notebooks":
                lib = ST["library"]
                if not lib:
                    return self._send(400, {"error": "notebooks need the library (start without --vault)"})
                act = d.get("action")
                try:
                    with WRITE_LOCK:
                        if act == "create":
                            slug = lib.create(d.get("name", ""), d.get("description", ""),
                                              template=vault if d.get("copy_settings", True) else None)
                            if d.get("switch", True):
                                lib.use(slug)
                                ST["vault"] = lib.vault(slug)
                            return self._send(200, {"ok": True, "slug": slug})
                        if act == "use":
                            slug = lib.use(d.get("slug", ""))
                            ST["vault"] = lib.vault(slug)
                            if not ST["vault"].exists():
                                init_vault(ST["vault"].root, sample=False)
                            return self._send(200, {"ok": True, "slug": slug})
                        if act == "rename":
                            lib.rename(d.get("slug", ""), d.get("name"), d.get("description"))
                            return self._send(200, {"ok": True})
                        if act in ("archive", "restore"):
                            lib.archive(d.get("slug", ""), act == "archive")
                            return self._send(200, {"ok": True})
                        if act == "remove":
                            folder = lib.remove(d.get("slug", ""))
                            if ST["vault"].root == folder.resolve():
                                ST["vault"] = lib.vault()
                            return self._send(200, {"ok": True, "folder_kept": str(folder)})
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(400, {"error": "unknown action"})
            if u.path == "/api/topics":
                act, topic = d.get("action"), (d.get("topic") or "").strip()
                if not topic:
                    return self._send(400, {"error": "topic required"})
                if act == "move":
                    lib = ST["library"]
                    try:
                        if not lib:
                            raise ValueError("notebooks need the library")
                        if not topic_members(vault, topic)[0]:
                            raise ValueError(f"no pages tagged '{topic}'")
                        if d.get("new_notebook"):
                            slug = lib.create(d["new_notebook"], d.get("description", ""), template=vault)
                        else:
                            slug = lib.resolve(d.get("notebook", ""))
                        dest = lib.vault(slug)
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    src = vault
                    return self._send(200, {"job": start_job("move", lambda log: move_topic(
                        src, topic, dest, copy=bool(d.get("copy")), reingest=bool(d.get("reingest")), log=log,
                        llm=d.get("provider") or None)), "notebook": slug})
                try:
                    with WRITE_LOCK:
                        if act == "rename":
                            return self._send(200, rename_topic(vault, topic, d.get("to", ""), log=lambda *_: None))
                        if act == "untag":
                            return self._send(200, untag_topic(vault, topic, log=lambda *_: None))
                        if act == "delete":
                            return self._send(200, delete_topic(vault, topic, log=lambda *_: None))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(400, {"error": "unknown action"})
            if u.path == "/api/trash":
                try:
                    with WRITE_LOCK:
                        if d.get("action") == "restore":
                            return self._send(200, restore_trash(vault, d.get("id", "")))
                        if d.get("action") == "empty":
                            return self._send(200, {"emptied": empty_trash(vault, d.get("id") or None)})
                except (FileNotFoundError, ValueError) as e:
                    return self._send(404, {"error": str(e)})
                return self._send(400, {"error": "unknown action"})
            if u.path == "/api/config":
                try:
                    with WRITE_LOCK:
                        save_config(vault, d)
                except (ValueError, TypeError) as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, {"ok": True})
            if u.path == "/api/secret":
                try:
                    save_secret(vault, d.get("env"), d.get("value", ""))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, {"ok": True})
            if u.path == "/api/providers":
                act, name = d.get("action"), str(d.get("name") or "")
                try:
                    with WRITE_LOCK:
                        if act == "add":
                            name = add_provider(vault, name, d.get("template") or "custom", d.get("fields") or {})
                            if d.get("key") and providers(vault.config(), vault)[name].get("api_key_env"):
                                save_secret(vault, providers(vault.config(), vault)[name]["api_key_env"], str(d["key"]))
                            return self._send(200, {"ok": True, "name": name})
                        if act == "update":
                            return self._send(200, {"ok": True, "name": update_provider(vault, name, d.get("fields") or {})})
                        if act == "remove":
                            return self._send(200, {"ok": True, **remove_provider(vault, name, bool(d.get("forget_key")))})
                        if act == "use-local":
                            return self._send(200, {"ok": True, "name": use_local_provider(vault, name)})
                except (ValueError, TypeError) as e:
                    return self._send(400, {"error": str(e)})
                return self._send(400, {"error": "unknown action"})
            if u.path == "/api/test":
                provs = providers(vault.config(), vault)
                name = d.get("provider", "local")
                if name not in provs:
                    return self._send(404, {"error": "unknown provider"})
                try:
                    return self._send(200, test_provider(provs[name], vault))
                except LLMError as e:
                    return self._send(200, {"ok": False, "error": str(e)})
            if u.path == "/api/clip":
                try:
                    with WRITE_LOCK:
                        dest, updated = save_clip(vault, d)
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                rel = dest.relative_to(vault.root).as_posix()
                out = {"path": rel, "updated": updated, "notebook": vault.notebook or ""}
                if d.get("ingest"):
                    T = Threads(vault)
                    th = T.create(("Update clip: " if updated else "Clip: ") + (d.get("title") or rel))
                    item = T.add_item(th["id"], "ingest", {"files": [rel], "topic": d.get("topic") or "", "clip": d.get("url") or "", "updated": updated})
                    out.update(self._started(th["id"], item["id"], start_job(
                        "ingest", lambda log: [ingest(vault, dest, log, d.get("topic") or None, d.get("provider") or None)],
                        T.finish(th["id"], item["id"])), vault))
                return self._send(200, out)
            if u.path == "/api/upload":
                name = Path(d.get("name") or "upload.md").name
                if name.startswith("."):
                    return self._send(400, {"error": "bad name"})
                dest = vault.raw / name
                n = 1
                while dest.exists():
                    dest = vault.raw / f"{Path(name).stem}-{n}{Path(name).suffix}"
                    n += 1
                vault.raw.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(base64.b64decode(d.get("b64") or ""))
                return self._send(200, {"path": dest.relative_to(vault.root).as_posix()})
            if u.path == "/api/new":
                title = clean_title(d.get("title"))
                if vault.find(title):
                    return self._send(200, {"path": vault.find(title).relative_to(vault.root).as_posix()})
                ptype = d.get("type") if d.get("type") in TYPE_DIRS else "concept"
                with WRITE_LOCK:
                    p = vault.write_page(title, ptype, f"# {title}\n\n", {"summary": ""})
                    vault.rebuild_index()
                return self._send(200, {"path": p.relative_to(vault.root).as_posix()})
            return self._send(404, {"error": "not found"})

    return H


def auto_ingest_loop(get_vault, interval=15):
    tried = set()  # don't retry the same file forever if the LLM is down or the file is unreadable
    while True:
        time.sleep(interval)
        try:
            vault = get_vault()
            if any(j["status"] == "running" for j in JOBS.values()):
                continue
            lib = vault.library
            boxes = [lib.vault(nb["slug"]) for nb in lib.listing() if nb.get("inbox") and not nb.get("archived")] if lib else \
                ([vault] if any(_inbox_files(vault.root, 5)) else [])
            for v in boxes:
                if any(_inbox_files(v.root, 5)):
                    start_job("ingest", lambda log, v=v: inbox_and_ingest(v, log, settle=5))
                    break
            else:
                pending = [p for p in vault.pending_raws() if (p, p.stat().st_mtime) not in tried]
                tried.update((p, p.stat().st_mtime) for p in pending)
                if pending:
                    start_job("ingest", lambda log, ps=pending, v=vault: [ingest(v, p, log) for p in ps if p.exists()])
        except Exception as e:
            print("auto-ingest:", e)


def serve(vault, port=8787, open_browser=True, auto=False):
    if not VIEWER.exists():
        raise SystemExit(f"viewer missing: {VIEWER}")
    vault.rebuild_index()
    handler = make_handler(vault, port, vault.library)
    httpd = QuietHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"WiseWiki viewer → {url}   (vault: {vault.root})   Ctrl+C to stop")
    if auto:
        print("auto-ingest: watching raw/ and every notebook's inbox/ for new files")
        current = vault.library.vault if vault.library else (lambda: vault)
        threading.Thread(target=auto_ingest_loop, args=(current,), daemon=True).start()
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
