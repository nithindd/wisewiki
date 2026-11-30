"""wisewiki.vault: Vault (one notebook on disk) and Library (all notebooks)."""

import hashlib
import json
import re
import sys
from pathlib import Path

from . import config
from .config import DEFAULT_CONFIG, REV_DIR, SOURCE_EXT, SPECIAL, TYPE_DIRS, _env
from .util import _slug, clean_title, dump_frontmatter, parse_frontmatter, stamp, today


def migrate_legacy_names(folder):
    """Before v0.22 the app was "LLM Wiki": rename llmwiki.json → wisewiki.json and .llmwiki/ → .wisewiki/ once."""
    folder = Path(folder)
    for old, new in (("llmwiki.json", "wisewiki.json"), (".llmwiki", ".wisewiki")):
        o, n = folder / old, folder / new
        try:
            if o.exists() and not n.exists():
                o.rename(n)
        except OSError as e:
            print(f"warning: could not rename {o} to {n}: {e}", file=sys.stderr)


class Vault:
    def __init__(self, root, library=None, notebook=None):
        self.root = Path(root).resolve()
        migrate_legacy_names(self.root)
        self.raw = self.root / "raw"
        self.wiki = self.root / "wiki"
        self.library = library          # Library this vault is a notebook of (shared keys, usage, budgets)
        self.notebook = notebook

    @property
    def shared(self):
        """Folder for state shared by all notebooks (usage ledger); the vault itself when standalone."""
        return (self.library.home if self.library else self.root) / ".wisewiki"

    # config
    def config(self):
        cfg = dict(DEFAULT_CONFIG)
        f = self.root / "wisewiki.json"
        if f.exists():
            try:
                cfg.update(json.loads(f.read_text("utf8")))
            except Exception as e:
                print(f"warning: could not parse {f}: {e}", file=sys.stderr)
        for k, default in DEFAULT_CONFIG.items():
            env = _env(k.upper())
            if env is None:
                continue
            if isinstance(default, (dict, list)):
                try:
                    cfg[k] = json.loads(env)
                except ValueError:
                    print(f"warning: WISEWIKI_{k.upper()} must be JSON", file=sys.stderr)
            elif isinstance(default, bool):
                cfg[k] = env.lower() in ("1", "true", "yes")
            else:
                cfg[k] = type(default)(env) if not isinstance(default, str) else env
        if self.library:                 # budgets are global across notebooks
            lb = self.library.data().get("budget")
            if lb:
                cfg["budget"] = lb
        return cfg

    def secrets(self):
        """API keys kept out of wisewiki.json: <library>/.secrets.json (shared by all notebooks), overridden by
        vault/.secrets.json, e.g. {"ANTHROPIC_API_KEY": "sk-ant-…"}."""
        out = {}
        files = ([self.library.home / ".secrets.json"] if self.library else []) + [self.root / ".secrets.json"]
        for f in files:
            if f.exists():
                try:
                    out.update(json.loads(f.read_text("utf8")))
                except Exception as e:
                    print(f"warning: could not parse {f}: {e}", file=sys.stderr)
        return out

    def exists(self):
        return self.wiki.is_dir()

    # pages
    def pages(self):
        """lower(title) -> Path, for every wiki page (title == filename stem, like Obsidian)."""
        out = {}
        if self.wiki.exists():
            for p in sorted(self.wiki.rglob("*.md")):
                if any(part.startswith(".") for part in p.relative_to(self.root).parts):
                    continue
                out.setdefault(p.stem.lower(), p)
        return out

    def find(self, title):
        return self.pages().get(clean_title(title).lower()) or self.pages().get(str(title).strip().lower())

    def read_page(self, path):
        text = Path(path).read_text("utf8", errors="replace")
        meta, body = parse_frontmatter(text)
        return meta, body

    def write_page(self, title, ptype, body, meta_extra=None, path=None):
        title = clean_title(title)
        if path is None:
            existing = self.find(title)
            path = existing or (self.wiki / TYPE_DIRS.get(ptype, "concepts") / f"{title}.md")
        path = Path(path)
        rec = getattr(self, "recorder", None)
        if rec is not None:                    # an ingest run is recording what it changes (for checks and undo)
            rec.touch(path)
        old_meta = {}
        if path.exists():
            old_meta, _ = self.read_page(path)
        meta = {"title": title, "type": old_meta.get("type") or ptype}
        meta.update({k: v for k, v in old_meta.items() if k not in ("title", "type", "updated")})
        for k, v in (meta_extra or {}).items():
            if k in ("sources", "topics"):
                merged = list(old_meta.get(k) or [])
                for s in v:
                    if s not in merged:
                        merged.append(s)
                meta[k] = merged
            elif v not in (None, ""):
                meta[k] = v
        meta.setdefault("created", today())
        meta["updated"] = today()
        if not (meta_extra or {}).get("stub"):
            meta.pop("stub", None)  # a real write fleshes out a stub
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump_frontmatter(meta) + "\n" + body.strip() + "\n", "utf8")
        return path

    def page_meta_all(self):
        out = []
        for key, p in self.pages().items():
            if key in SPECIAL:
                continue
            meta, body = self.read_page(p)
            out.append({"title": p.stem, "path": p, "meta": meta, "body": body})
        return out

    def ingested_raws(self):
        done = set()
        for pg in self.page_meta_all():
            r = pg["meta"].get("raw")
            if r:
                done.add(str(r).replace("\\", "/"))
        return done

    def pending_raws(self):
        if not self.raw.exists():
            return []
        done = self.ingested_raws()
        out = []
        for p in sorted(self.raw.rglob("*")):
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in SOURCE_EXT and REV_DIR not in p.relative_to(self.raw).parts[:1]:
                rel = p.relative_to(self.root).as_posix()
                if rel not in done:
                    out.append(p)
        return out

    def rebuild_index(self):
        from .timeline import write_timeline   # local import avoids a circular import
        groups = {"topic": [], "source": [], "entity": [], "concept": [], "analysis": [], "output": [], "other": []}
        for pg in self.page_meta_all():
            t = pg["meta"].get("type", "other")
            groups.get(t, groups["other"]).append(pg)
        names = {"topic": "Topics", "source": "Sources", "entity": "Entities", "concept": "Concepts",
                 "analysis": "Analyses & answers", "output": "Outputs (reports, guides, slides)", "other": "Other"}
        total = sum(len(v) for v in groups.values())
        lines = ["---", 'title: "index"', "type: index", f"updated: {today()}", "---", "",
                 "# Index", "",
                 f"Catalog of every page in the wiki ({total} pages). Maintained automatically by WiseWiki — "
                 "the LLM reads this first when answering questions. See also [[overview]], [[timeline]] and [[log]].", ""]
        for key in ["topic", "source", "entity", "concept", "analysis", "output", "other"]:
            items = sorted(groups[key], key=lambda x: x["title"].lower())
            if not items:
                continue
            lines += [f"## {names[key]} ({len(items)})", ""]
            for pg in items:
                summ = str(pg["meta"].get("summary") or "").strip()
                n = len(pg["meta"].get("sources") or [])
                extra = f" · {n} source{'s' if n != 1 else ''}" if key in ("entity", "concept") and n else ""
                stub = " · *stub*" if str(pg["meta"].get("stub", "")).lower() == "true" else ""
                lines.append(f"- [[{pg['title']}]]" + (f" — {summ}" if summ else "") + extra + stub)
            lines.append("")
        (self.wiki / "index.md").write_text("\n".join(lines), "utf8")
        write_timeline(self)
        self.write_catalog()

    def catalog_records(self):
        """One machine-readable record per page: what index.jsonl holds."""
        from .quality import citation_stats, contradicted_titles, page_confidence   # local import avoids a circular import
        from .relations import page_relations   # local import avoids a circular import
        from .timeline import page_events   # local import avoids a circular import
        out = []
        allp = self.page_meta_all()
        contra = contradicted_titles(allp)
        stale = int(self.config().get("stale_days") or 0)
        for pg in sorted(allp, key=lambda x: x["path"].relative_to(self.root).as_posix().lower()):
            m = pg["meta"]
            conf, why = page_confidence(m, pg["body"], pg["title"].lower() in contra, stale)
            cs = citation_stats(pg["body"]) if m.get("type") in ("entity", "concept") else None
            raw = pg["path"].read_bytes()
            listify = lambda v: [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v not in (None, "") else [])
            out.append({"path": pg["path"].relative_to(self.root).as_posix(), "title": pg["title"], "type": m.get("type", "other"),
                        "summary": str(m.get("summary") or ""), "topics": listify(m.get("topics")), "tags": listify(m.get("tags")),
                        "sources": listify(m.get("sources")), "raw": str(m.get("raw") or ""), "url": str(m.get("url") or ""),
                        "created": str(m.get("created") or ""), "updated": str(m.get("updated") or ""),
                        "private": str(m.get("private", "")).lower() in ("true", "yes", "1"),
                        "stub": str(m.get("stub", "")).lower() == "true",
                        "relations": [{"type": r["type"], "to": str(r["to"])} for r in page_relations(m)],
                        "confidence": conf, "confidence_why": why,
                        "citation_coverage": cs["coverage"] if cs and cs["claims"] else None,
                        "events": [{k: e[k] for k in ("date", "what", "sources")} for e in page_events(pg["body"])],
                        "words": len(re.findall(r"\w+", pg["body"])), "sha256": hashlib.sha256(raw).hexdigest()})
        return out

    def write_catalog(self):
        """wiki/index.jsonl — the machine-readable catalogue (index.md is the human one). Rebuilt by code, never by the LLM."""
        recs = self.catalog_records()
        (self.wiki / "index.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), "utf8")
        return recs

    def log(self, kind, title, details=""):
        f = self.wiki / "log.md"
        if not f.exists():
            f.write_text("---\ntitle: \"log\"\ntype: log\n---\n\n# Log\n\nAppend-only record of everything done to the wiki.\n\n", "utf8")
        with f.open("a", encoding="utf8") as fh:
            fh.write(f"\n## [{stamp()}] {kind} | {title}\n")
            if details:
                fh.write(details.rstrip() + "\n")

    def schema(self, limit=5000):
        for name in ("AGENTS.md", "CLAUDE.md"):
            f = self.root / name
            if f.exists():
                return f.read_text("utf8")[:limit]
        return ""

    def index_text(self, limit=9000):
        f = self.wiki / "index.md"
        if not f.exists():
            self.rebuild_index()
        _, body = parse_frontmatter(f.read_text("utf8"))
        return body[:limit]

    # ── services: the operations on this vault, as objects (each lives in wisewiki/<module>.py) ──

    @property
    def answerer(self):
        from .answering import Answerer   # local import avoids a circular import
        return Answerer(self)

    @property
    def deep_researcher(self):
        from .deep import DeepResearcher   # local import avoids a circular import
        return DeepResearcher(self)

    @property
    def evaluator(self):
        from .evaluation import Evaluator   # local import avoids a circular import
        return Evaluator(self)

    @property
    def hooks(self):
        from .hooks import Hooks   # local import avoids a circular import
        return Hooks(self)

    @property
    def importer(self):
        from .importer import Importer   # local import avoids a circular import
        return Importer(self)

    @property
    def inbox(self):
        from .inbox import Inbox   # local import avoids a circular import
        return Inbox(self)

    @property
    def ingestor(self):
        from .ingestion import Ingestor   # local import avoids a circular import
        return Ingestor(self)

    @property
    def linter(self):
        from .linting import Linter   # local import avoids a circular import
        return Linter(self)

    @property
    def outputs(self):
        from .outputs import Outputs   # local import avoids a circular import
        return Outputs(self)

    @property
    def privacy(self):
        from .privacy import Privacy   # local import avoids a circular import
        return Privacy(self)

    @property
    def relations(self):
        from .relations import Relations   # local import avoids a circular import
        return Relations(self)

    @property
    def researcher(self):
        from .web_research import Researcher   # local import avoids a circular import
        return Researcher(self)

    @property
    def retractor(self):
        from .retraction import Retractor   # local import avoids a circular import
        return Retractor(self)

    @property
    def retrieval(self):
        from .search import Retrieval   # local import avoids a circular import
        return Retrieval(self)

    @property
    def revisions(self):
        from .revisions import Revisions   # local import avoids a circular import
        return Revisions(self)

    @property
    def settings(self):
        from .settings import Settings   # local import avoids a circular import
        return Settings(self)

    @property
    def timeline(self):
        from .timeline import Timeline   # local import avoids a circular import
        return Timeline(self)

    @property
    def topic_manager(self):
        from .topic_ops import TopicManager   # local import avoids a circular import
        return TopicManager(self)

    @property
    def usage(self):
        from .metering import Usage   # local import avoids a circular import
        return Usage(self)

    @property
    def web(self):
        from .web import WebSources   # local import avoids a circular import
        return WebSources(self)


class Library:
    def __init__(self, home=None):
        self.home = Path(home or config.LIB_HOME).resolve()
        migrate_legacy_names(self.home)
        self.file = self.home / "notebooks.json"

    def data(self):
        if self.file.exists():
            try:
                d = json.loads(self.file.read_text("utf8"))
                d.setdefault("notebooks", {})
                d.setdefault("budget", {})
                if d["notebooks"]:
                    if d.get("active") not in d["notebooks"]:
                        d["active"] = next(iter(d["notebooks"]))
                    return d
            except Exception as e:
                print(f"warning: could not parse {self.file}: {e}", file=sys.stderr)
        # first run: the existing ./vault becomes the "Main" notebook
        return {"active": "main", "budget": {},
                "notebooks": {"main": {"name": "Main", "path": "vault", "description": "", "created": today()}}}

    def save(self, d):
        self.home.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", "utf8")

    def resolve(self, key):
        d = self.data()
        if key in d["notebooks"]:
            return key
        for slug, nb in d["notebooks"].items():
            if str(nb.get("name", "")).lower() == str(key).lower():
                return slug
        raise ValueError(f"no notebook '{key}'. Notebooks: {', '.join(nb['name'] for nb in d['notebooks'].values())}")

    def path(self, slug):
        p = Path(self.data()["notebooks"][slug]["path"]).expanduser()
        return p if p.is_absolute() else self.home / p

    def active(self):
        return self.data()["active"]

    def vault(self, slug=None):
        slug = self.resolve(slug) if slug else self.active()
        return Vault(self.path(slug), library=self, notebook=slug)

    def create(self, name, description="", template=None, path=None):
        from .scaffold import init_vault   # local import avoids a circular import
        name = re.sub(r"\s+", " ", str(name)).strip()[:80]
        if not name:
            raise ValueError("notebook needs a name")
        d = self.data()
        if any(nb["name"].lower() == name.lower() for nb in d["notebooks"].values()):
            raise ValueError(f"a notebook called '{name}' already exists")
        slug = base = _slug(name, 40)
        n = 2
        while slug in d["notebooks"]:
            slug, n = f"{base}-{n}", n + 1
        rel = path or f"notebooks/{slug}"
        root = Path(rel) if Path(rel).is_absolute() else self.home / rel
        init_vault(root, sample=False, description=description, settings_from=template)
        d["notebooks"][slug] = {"name": name, "path": str(rel), "description": description, "created": today()}
        self.save(d)
        return slug

    def use(self, key):
        d = self.data()
        if d["notebooks"][self.resolve(key)].get("archived"):
            raise ValueError("that notebook is archived — restore it first")
        d["active"] = self.resolve(key)
        self.save(d)
        return d["active"]

    def rename(self, key, name=None, description=None):
        d = self.data()
        slug = self.resolve(key)
        if name:
            d["notebooks"][slug]["name"] = re.sub(r"\s+", " ", name).strip()[:80]
        if description is not None:
            d["notebooks"][slug]["description"] = description
        self.save(d)

    def remove(self, key):
        """Unregister a notebook. Its folder is NOT deleted."""
        d = self.data()
        slug = self.resolve(key)
        if len(d["notebooks"]) == 1:
            raise ValueError("can't remove the only notebook")
        folder = self.path(slug)
        del d["notebooks"][slug]
        if d["active"] == slug:
            d["active"] = next(iter(d["notebooks"]))
        self.save(d)
        return folder

    def archive(self, key, on=True):
        """Archive (or restore) a notebook: kept on disk and searchable by hand, but hidden from the switcher,
        the inbox watcher and cross-notebook reports."""
        d = self.data()
        slug = self.resolve(key)
        if on:
            if slug == d["active"]:
                raise ValueError("switch to another notebook before archiving this one")
            if sum(1 for s, nb in d["notebooks"].items() if not nb.get("archived") and s != slug) == 0:
                raise ValueError("can't archive the last active notebook")
            d["notebooks"][slug]["archived"] = today()
        else:
            d["notebooks"][slug].pop("archived", None)
        self.save(d)
        return slug

    def listing(self):
        from .inbox import _inbox_files   # local import avoids a circular import
        d = self.data()
        out = []
        for slug, nb in d["notebooks"].items():
            root = self.path(slug)
            pages = sources = 0
            wiki = root / "wiki"
            try:
                if wiki.is_dir():
                    for p in wiki.rglob("*.md"):
                        if p.stem.lower() in SPECIAL or any(x.startswith(".") for x in p.relative_to(wiki).parts):
                            continue
                        pages += 1
                        sources += p.parent.name == "sources"
            except OSError as e:                  # an unreadable notebook must not hide all the others
                print(f"warning: could not count pages in {root}: {e}", file=sys.stderr)
            out.append({"slug": slug, "name": nb.get("name", slug), "description": nb.get("description", ""),
                        "path": str(root), "active": slug == d["active"], "pages": pages, "sources": sources,
                        "exists": wiki.is_dir(), "archived": nb.get("archived") or "",
                        "inbox": sum(1 for _ in _inbox_files(root)) if (root / "inbox").is_dir() else 0})
        return out
