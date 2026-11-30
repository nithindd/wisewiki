"""wisewiki.ingestion: Ingest: compile sources into pages as checked, undoable runs."""

import json
import os
import re
import shutil
import time
from pathlib import Path

from .config import SPECIAL, WIKILINK_RE
from .util import _sha, clean_body, clean_title, parse_frontmatter, today
from .readers import read_source
from .routing import Router
from .privacy import is_private, private_titles
from .prompts import CONDENSE_PROMPT, PLAN_PROMPT, SOURCE_PROMPT, SYS_EDITOR, WRITE_PROMPT
from .relations import page_relations, propose_relations, relation_types
from .search import neighbourhood_text
from .quality import normalize_citations
from .timeline import normalize_timeline, page_events
from .hooks import _post_hook, run_hooks
from .web import fetch_url
from .topic_ops import update_topic_hub
from .answering import relevant_index
from .util import VaultService


# ───────────────────────────── operations ─────────────────────────────

def condense(router, text, max_chars, log):
    chunk = max(4000, max_chars // 2)
    parts = [text[i:i + chunk] for i in range(0, len(text), chunk)]
    log(f"  source is {len(text):,} chars — condensing {len(parts)} chunks first")
    notes = []
    for i, part in enumerate(parts, 1):
        log(f"  · condensing chunk {i}/{len(parts)}")
        notes.append(router.chat("condense", SYS_EDITOR, CONDENSE_PROMPT.format(i=i, n=len(parts), text=part)))
    joined = "\n\n".join(notes)
    return joined[:max_chars]


class RunRecord:
    def __init__(self, vault, op, label=""):
        self.vault, self.op, self.label = vault, op, str(label)
        self.id = f"run-{time.strftime('%Y%m%d-%H%M%S')}-{os.urandom(2).hex()}"
        self.dir = vault.root / ".wisewiki" / "runs"
        self.snap = self.dir / self.id
        self.started = time.time()
        self.pages = {}                       # rel path -> {"existed", "before_sha", "snapshot"}

    def touch(self, path):
        """Called by Vault.write_page before a page is written: keep its previous content once."""
        path = Path(path)
        try:
            rel = path.resolve().relative_to(self.vault.root.resolve()).as_posix()
        except ValueError:
            return
        if rel in self.pages or path.stem.lower() in SPECIAL:
            return
        entry = {"existed": path.exists(), "before_sha": _sha(path), "snapshot": None}
        if path.exists():
            self.snap.mkdir(parents=True, exist_ok=True)
            snap = self.snap / f"{len(self.pages):04d}.md"
            shutil.copy2(path, snap)
            entry["snapshot"] = snap.relative_to(self.vault.root).as_posix()
        self.pages[rel] = entry

    def save(self, status, result=None, checks=None, error=None):
        self.dir.mkdir(parents=True, exist_ok=True)
        pages = [{"path": rel, **e, "after_sha": _sha(self.vault.root / rel)} for rel, e in self.pages.items()]
        rec = {"id": self.id, "op": self.op, "label": self.label, "notebook": self.vault.notebook, "started": self.started,
               "finished": time.time(), "status": status, "error": error, "pages": pages,
               "result": {k: v for k, v in (result or {}).items() if k in ("source", "created", "updated", "usage", "raw", "relations")},
               "checks": checks or []}
        (self.dir / f"{self.id}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf8")
        return rec


class Ingestor(VaultService):
    """Compiles sources into wiki pages as checked, undoable runs.

    Get one with vault.ingestor; the module-level functions below do the same for code written before the package."""

    def verify_ingest(self, res, pages_touched):
        """Independent checks of what an ingest says it did. Returns a list of {check, ok, level, detail}."""
        vault = self.vault
        checks = []
        def add(name, ok, detail="", level="error"):
            checks.append({"check": name, "ok": bool(ok), "level": "ok" if ok else level, "detail": detail})
        raw = res.get("raw", "")
        add("raw source is saved", raw and (vault.root / raw).exists(), raw)
        src_path = vault.find(res.get("source") or "")
        meta = vault.read_page(src_path)[0] if src_path else {}
        add("source page written", src_path and meta.get("type") == "source" and str(meta.get("raw") or "") == raw,
            f"[[{res.get('source')}]]" if src_path else f"[[{res.get('source')}]] is missing")
        planned = list(res.get("created") or []) + list(res.get("updated") or [])
        missing = [t for t in planned if not vault.find(t)]
        add("every planned page exists", not missing, ", ".join(missing) or f"{len(planned)} pages")
        bad_fm, no_src = [], []
        for rel in pages_touched:
            f = vault.root / rel
            if not f.exists():
                continue
            try:
                m, body = vault.read_page(f)
            except Exception:
                bad_fm.append(rel)
                continue
            if not m.get("title") or not m.get("type"):
                bad_fm.append(rel)
            if m.get("type") in ("entity", "concept") and res.get("source") and (
                    res["source"] not in (m.get("sources") or []) or f"[[{res['source']}" not in body):
                no_src.append(f.stem)
        add("frontmatter is valid", not bad_fm, ", ".join(bad_fm) or "title and type on every page")
        add("pages link back to their source", not no_src, ", ".join(no_src) or "provenance kept")
        titles = {k.lower() for k in vault.pages()}
        unresolved = set()
        for rel in pages_touched:
            f = vault.root / rel
            if f.exists():
                for mm in WIKILINK_RE.finditer(vault.read_page(f)[1]):
                    tgt = clean_title(mm.group(1)).lower()
                    if tgt and tgt not in titles and tgt not in SPECIAL:
                        unresolved.add(clean_title(mm.group(1)))
        add("links resolve", not unresolved, (", ".join(sorted(unresolved)[:8]) + (" …" if len(unresolved) > 8 else "")) or "all links resolve",
            level="warn")
        types, broken_rel = relation_types(vault.config()), []
        for rel in pages_touched:
            f = vault.root / rel
            if f.exists():
                for r in page_relations(vault.read_page(f)[0]):
                    if r["type"] not in types or not vault.find(str(r["to"])):
                        broken_rel.append(f"{f.stem} —{r['type']}→ {r['to']}")
        add("relationships are valid", not broken_rel, ", ".join(broken_rel[:6]) or "types and targets check out")
        cat = {r["title"] for r in vault.catalog_records()}
        idx = (vault.wiki / "index.md").read_text("utf8") if (vault.wiki / "index.md").exists() else ""
        uncat = [t for t in [res.get("source")] + planned if t and (t not in cat or f"[[{t}]]" not in idx)]
        add("catalogued in index.md and index.jsonl", not uncat, ", ".join(uncat) or "all pages listed")
        tl = res.get("timeline") or {}
        if tl.get("events") or tl.get("dropped"):
            bad = tl.get("dropped") or []
            add("timeline dates are valid", not bad,
                (f"dropped {len(bad)} line(s): " + "; ".join(f"{d['page']}: {d['why']}" for d in bad[:3])) if bad else f"{tl.get('events', 0)} dated event(s)",
                level="warn")
        return checks

    def list_runs(self, limit=50):
        vault = self.vault
        d = vault.root / ".wisewiki" / "runs"
        out = []
        if d.exists():
            for f in sorted(d.glob("run-*.json"), reverse=True)[:limit]:
                try:
                    r = json.loads(f.read_text("utf8"))
                except Exception:
                    continue
                out.append({k: r.get(k) for k in ("id", "op", "label", "status", "started", "finished", "result")} |
                           {"pages": len(r.get("pages") or []), "failed_checks": sum(1 for c in r.get("checks") or [] if not c["ok"])})
        return out

    def undo_run(self, run_id, force=False, log=print):
        """Put every page an ingest touched back as it was: restore changed pages, remove pages it created.
        Refuses (unless force) when a page was changed again after the run, so later work is not lost silently."""
        vault = self.vault
        if not re.match(r"^run-[\w-]+$", str(run_id)):
            raise ValueError("bad run id")
        f = vault.root / ".wisewiki" / "runs" / f"{run_id}.json"
        if not f.exists():
            raise ValueError(f"no run {run_id}")
        rec = json.loads(f.read_text("utf8"))
        if rec.get("status") == "undone":
            raise ValueError("this run was already undone")
        conflicts = [pg["path"] for pg in rec["pages"] if _sha(vault.root / pg["path"]) != pg.get("after_sha")]
        if conflicts and not force:
            return {"ok": False, "conflicts": conflicts,
                    "message": f"{len(conflicts)} page(s) changed after this run; undoing would discard those changes too."}
        keep = vault.root / ".wisewiki" / "runs" / run_id / "before-undo"     # the undo itself can be reversed by hand
        restored, removed = [], []
        for i, pg in enumerate(rec["pages"]):
            target = vault.root / pg["path"]
            if target.exists():
                keep.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, keep / f"{i:04d}-{target.name}")
            if pg["existed"] and pg.get("snapshot") and (vault.root / pg["snapshot"]).exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(vault.root / pg["snapshot"], target)
                restored.append(target.stem)
            elif not pg["existed"] and target.exists():
                target.unlink()
                removed.append(target.stem)
        hubs = set()
        for pg in vault.page_meta_all():                              # topic hubs may list removed pages
            if pg["meta"].get("type") == "topic" and pg["meta"].get("topic"):
                hubs.add(str(pg["meta"]["topic"]))
        for tp in hubs:
            update_topic_hub(vault, tp)
        vault.rebuild_index()
        pf = vault.root / ".wisewiki" / "proposals" / f"{run_id}.json"
        if pf.exists():                                               # its links went with the pages; queued ones no longer apply
            prs = json.loads(pf.read_text("utf8"))
            for it in prs.get("items") or []:
                if it.get("status") in ("applied", "accepted"):
                    it["status"] = "undone"
                elif it.get("status") == "queued":
                    it["status"] = "dropped"
            pf.write_text(json.dumps(prs, ensure_ascii=False, indent=1), "utf8")
        rec.update(status="undone", undone=time.time(), undo={"restored": restored, "removed": removed, "forced": bool(conflicts)})
        f.write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf8")
        vault.log("undo", rec.get("label") or run_id, f"- run: `{run_id}`\n- restored: " + ", ".join(f"[[{x}]]" for x in restored)
                  + "\n- removed: " + ", ".join(removed))
        log(f"↩ undid {run_id}: restored {len(restored)} page(s), removed {len(removed)}")
        return {"ok": True, "restored": restored, "removed": removed, "conflicts": conflicts}

    def ingest(self, src, log=print, topic=None, llm=None, profile=None):
        """Compile one source into the wiki, recording and checking what changed (see RunRecord)."""
        vault = self.vault
        run = RunRecord(vault, "ingest", label=str(src))
        prev, vault.recorder = getattr(vault, "recorder", None), run
        try:
            res = self._ingest(src, log, topic, llm, profile)
        except BaseException as e:
            vault.recorder = prev
            if run.pages:                            # something was written before it failed: keep it undoable
                run.save("error", error=str(e))
                log(f"  run {run.id} recorded (failed part-way; it can be undone)")
            raise
        vault.recorder = prev
        checks = self.verify_ingest(res, list(run.pages))
        bad = [c for c in checks if not c["ok"] and c["level"] == "error"]
        warn = [c for c in checks if not c["ok"] and c["level"] == "warn"]
        run.label = res.get("raw") or run.label
        run.save("checked" if not bad else "failed-checks", res, checks)
        log(f"  checks: {sum(c['ok'] for c in checks)}/{len(checks)} passed"
            + "".join(f"\n  ✗ {c['check']}: {c['detail']}" for c in bad) + "".join(f"\n  ⚠ {c['check']}: {c['detail']}" for c in warn))
        out = {**res, "run": run.id, "checks": checks}
        _post_hook(vault, "post-ingest", out, log)
        return out

    def _ingest(self, src, log=print, topic=None, llm=None, profile=None):
        """Compile one source into the wiki. `llm` = provider name to use for every step (default: routing)."""
        vault = self.vault
        if isinstance(src, str) and re.match(r"^https?://", src.strip()):
            src = fetch_url(vault, src.strip(), topic, log)
        cfg = vault.config()
        src = Path(src)
        if not src.is_absolute() and not src.exists():
            for base in (vault.raw, vault.root):          # "paper.md" or "raw/paper.md", relative to the notebook
                if (base / src).exists():
                    src = base / src
                    break
        src = src.resolve()
        if not src.exists():
            raise SystemExit(f"not found: {src}")
        # raw/ is the immutable source of truth — copy outside files in
        try:
            src.relative_to(vault.raw)
        except ValueError:
            dest = vault.raw / src.name
            n = 1
            while dest.exists() and dest.read_bytes() != src.read_bytes():
                dest = vault.raw / f"{src.stem}-{n}{src.suffix}"
                n += 1
            vault.raw.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copy2(src, dest)
            log(f"  copied into {dest.relative_to(vault.root)}")
            src = dest
        rel = src.relative_to(vault.root).as_posix()
        if not topic and src.suffix.lower() in (".md", ".markdown"):
            topic = parse_frontmatter(src.read_text("utf8", errors="replace")[:4000])[0].get("topic") or None
        topic = clean_title(topic) if topic else None
        src_fm = parse_frontmatter(src.read_text("utf8", errors="replace")[:4000])[0] if src.suffix.lower() in (".md", ".markdown") else {}
        router = Router(vault, override=llm, topic=topic, log=log, profile=profile, op="ingest", label=rel,
                        private=str(src_fm.get("private", "")).lower() in ("true", "yes", "1"))
        log(f"▶ ingest {rel}" + (f"  (topic: {topic})" if topic else "") + ("  [private: local only]" if router.private else ""))
        topic_note = (f'\nThe user filed this source under the topic "{topic}". Emphasize what it contributes to that topic.\n'
                      if topic else "")

        text = None
        for h in run_hooks(vault, "pre-ingest", {"file": rel, "topic": topic or ""}, log):
            if h["code"] not in (0, None):
                raise SystemExit(f"{rel}: the pre-ingest hook {h['script']} refused it" +
                                 (f": {h['stderr'].strip().splitlines()[-1]}" if h["stderr"].strip() else f" (exit {h['code']})"))
            try:
                j = json.loads(h["stdout"]) if h["ok"] and h["stdout"].strip().startswith("{") else {}
            except ValueError:
                j = {}
            if isinstance(j.get("text"), str) and j["text"].strip():
                text = j["text"].strip()
                log(f"  text supplied by hook {h['script']} ({len(text)} chars)")
        if text is None:
            text = read_source(src, vault, log, private=router.private).strip()
        if not text:
            raise SystemExit(f"{rel}: no text could be extracted")
        # a cloud model with a big context window can read much more of the source before condensing
        router.size = len(text)
        writer = router.provs[router.provider_for("write")]
        max_chars = int(writer.get("max_source_chars") or cfg["max_source_chars"])
        if len(text) > max_chars:
            text = condense(router, text, max_chars, log)

        hidden = set() if router.private else private_titles(vault, cfg)
        titles = [p.stem for k, p in vault.pages().items() if k not in SPECIAL and p.stem not in hidden]
        log("  planning which pages to create or update…")
        plan = router.json("plan", SYS_EDITOR, PLAN_PROMPT.format(
            schema=vault.schema(), index=neighbourhood_text(vault, src.stem + " " + text[:4000], hidden, public=router.is_cloud("plan")) +
            relevant_index(vault, src.stem + " " + text[:4000], cfg, public=router.is_cloud("plan")), name=src.name, text=text, topic_note=topic_note,
            max_pages=cfg["max_pages_per_ingest"]))

        prior = next((pg["title"] for pg in vault.page_meta_all() if pg["meta"].get("type") == "source"
                      and str(pg["meta"].get("raw") or "").replace("\\", "/") == rel), None)
        if prior:
            log(f"  this source was compiled before — updating [[{prior}]] and its pages")
        source_title = prior or clean_title(plan.get("source_title") or src.stem)
        if not prior and vault.find(source_title) and (vault.read_page(vault.find(source_title))[0].get("raw") not in (None, rel)):
            source_title = clean_title(f"{source_title} ({src.stem})")
        pages = []
        seen = {source_title.lower()}
        for p in plan.get("pages") or []:
            if not isinstance(p, dict) or not p.get("title"):
                continue
            t = clean_title(p["title"])
            if t.lower() in seen or t.lower() in SPECIAL:
                continue
            seen.add(t.lower())
            ptype = p.get("type") if p.get("type") in ("entity", "concept") else "concept"
            pages.append({"title": t, "type": ptype, "summary": str(p.get("summary") or ""), "reason": str(p.get("reason") or "")})
            if len(pages) >= int(cfg["max_pages_per_ingest"]):
                break
        log(f"  plan: source page [[{source_title}]] + {len(pages)} pages: " + ", ".join(p["title"] for p in pages))

        sibling_titles = [p["title"] for p in pages]
        titles_str = ", ".join(titles[:300]) or "(none yet)"
        touched, created, updated = [], [], []
        timeline_dropped = []

        for p in pages:
            existing_path = vault.find(p["title"])
            (updated if existing_path else created).append(p["title"])
            if existing_path:
                meta, body = vault.read_page(existing_path)
                mode = "UPDATE an existing wiki page with information from a new source. Rewrite the whole page, keeping all still-valid existing content."
                existing = f"\nCURRENT PAGE CONTENT:\n\"\"\"\n{body[:8000]}\n\"\"\"\n"
                p["title"] = existing_path.stem
                log(f"  ✎ updating [[{p['title']}]]")
            else:
                meta = {}
                mode = "CREATE a new wiki page."
                existing = ""
                log(f"  ＋ creating [[{p['title']}]]")
            page_private = bool(existing_path) and is_private(cfg, meta)
            if page_private and router.is_cloud("write"):
                log(f"    [[{p['title']}]] is private — rewritten with the local model")
            out = router.chat("write", SYS_EDITOR, WRITE_PROMPT.format(
                mode=mode, title=p["title"], ptype=p["type"], summary=p["summary"] or "(infer from source)",
                reason=p["reason"] or "(infer from source)", topic_note=topic_note, existing=existing, source_title=source_title, text=text,
                titles=titles_str, siblings=", ".join([source_title] + [s for s in sibling_titles if s != p["title"]])),
                force_local=page_private)
            body = clean_body(out, p["title"])
            # guarantee provenance: every source that ever fed this page stays linked
            all_sources = list(meta.get("sources") or []) + [source_title]
            missing_src = [s for s in dict.fromkeys(all_sources) if f"[[{s}" not in body]
            if missing_src:
                body += ("\n" if "## Sources" in body else "\n\n## Sources\n") + "\n".join(f"- [[{s}]]" for s in missing_src)
            body, evs, dropped = normalize_timeline(body, source_title)   # dates checked, events sorted and cited
            if dropped:
                log(f"  ⚠ [[{p['title']}]]: dropped {len(dropped)} timeline line(s) with a bad date: " + "; ".join(d["why"] for d in dropped))
                timeline_dropped += [{"page": p["title"], **d} for d in dropped]
            body, _ = normalize_citations(body)          # footnotes renumbered, merged and gathered at the end
            extra = {"sources": [source_title]}
            if router.private:
                extra["private"] = True
            if topic:
                extra["topics"] = [topic]
            if p["summary"] and not meta.get("summary"):
                extra["summary"] = p["summary"]
            path = vault.write_page(p["title"], p["type"], body, extra, path=existing_path)
            touched.append(path.stem)

        log(f"  ＋ writing source page [[{source_title}]]")
        out = router.chat("source", SYS_EDITOR, SOURCE_PROMPT.format(
            title=source_title, raw=rel, text=text, siblings=", ".join(touched) or "(none)", titles=titles_str))
        body = clean_body(out, source_title)
        missing = [t for t in touched if f"[[{t}" not in body]
        if missing:
            body += ("\n" if "## Related pages" in body else "\n\n## Related pages\n") + "\n".join(f"- [[{t}]]" for t in missing)
        src_meta = parse_frontmatter(src.read_text("utf8", errors="replace")[:4000])[0] if src.suffix.lower() in (".md", ".markdown") else {}
        vault.write_page(source_title, "source", body, {
            "summary": str(plan.get("source_summary") or ""), "raw": rel, "url": src_meta.get("source_url", ""),
            "ingested": today(), "topics": [topic] if topic else [], "private": True if router.private else None})

        rel_counts = {}
        run = getattr(vault, "recorder", None)
        if run is not None:
            rel_counts = propose_relations(vault, router, run.id, source_title, touched, text, log)
        hub = update_topic_hub(vault, topic) if topic else None
        if hub:
            log(f"  ↻ topic hub [[{hub}]] updated")
        vault.rebuild_index()
        usage = router.report()
        vault.log("ingest", source_title, f"- raw: `{rel}`\n- pages: " + ", ".join(f"[[{t}]]" for t in [source_title] + touched)
                  + (f"\n- models: {usage}" if usage else ""))
        log(f"✓ done: {1 + len(touched)} pages written" + (f"  ·  {usage}" if usage else ""))
        events = sum(len(page_events(vault.read_page(vault.find(t_))[1])) for t_ in touched if vault.find(t_))
        return {"source": source_title, "pages": [source_title] + touched, "usage": usage, "created": created, "updated": updated,
                "raw": rel, "source_new": not prior, "relations": rel_counts,
                "timeline": {"events": events, "dropped": timeline_dropped}}


# ── function API: each call builds the service and runs the method ──

def verify_ingest(vault, *args, **kwargs):
    """Independent checks of what an ingest says it did. Returns a list of {check, ok, level, detail}. (Same as Ingestor(vault).verify_ingest.)"""
    return Ingestor(vault).verify_ingest(*args, **kwargs)


def list_runs(vault, *args, **kwargs):
    """See Ingestor.list_runs. (Same as Ingestor(vault).list_runs.)"""
    return Ingestor(vault).list_runs(*args, **kwargs)


def undo_run(vault, *args, **kwargs):
    """Put every page an ingest touched back as it was: restore changed pages, remove pages it created. (Same as Ingestor(vault).undo_run.)"""
    return Ingestor(vault).undo_run(*args, **kwargs)


def ingest(vault, *args, **kwargs):
    """Compile one source into the wiki, recording and checking what changed (see RunRecord). (Same as Ingestor(vault).ingest.)"""
    return Ingestor(vault).ingest(*args, **kwargs)


def _ingest(vault, *args, **kwargs):
    """Compile one source into the wiki. `llm` = provider name to use for every step (default: routing). (Same as Ingestor(vault)._ingest.)"""
    return Ingestor(vault)._ingest(*args, **kwargs)
