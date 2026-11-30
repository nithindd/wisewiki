"""wisewiki.linting: Health checks and automatic fixes."""

import datetime as dt
import json
import re

from .config import SPECIAL
from .util import _sha, clean_title, dump_frontmatter, links_in, stamp, today
from .metering import page_usage
from .routing import Router
from .privacy import is_private, public_index_text
from .prompts import LINT_PROMPT, SYS_EDITOR
from .relations import list_proposals, page_relations, relation_types
from .quality import citation_stats, contradicted_titles, normalize_citations, page_confidence
from .timeline import bad_event_lines, normalize_timeline
from .hooks import _post_hook
from .ingestion import RunRecord
from .outputs import stale_outputs
from .util import VaultService


LINT_SEVERITY = ("error", "warning", "info")
FIX_CLASSES = ("AUTO", "SUGGEST", "REVIEW")


class Linter(VaultService):
    """Health checks with a severity and fix class per finding, and the automatic fixes.

    Get one with vault.linter; the module-level functions below do the same for code written before the package."""

    def lint_findings(self):
        """Every lint check, as findings: {id, check, severity, fix (AUTO | SUGGEST | REVIEW), page, detail, action}.
        AUTO = code can fix it safely · SUGGEST = a ready fix for you to accept · REVIEW = needs your judgement."""
        vault = self.vault
        cfg = vault.config()
        pages = vault.pages()
        allp = vault.page_meta_all()
        titles = {pg["title"].lower(): pg for pg in allp}
        out = []

        def add(check, severity, fix, page, detail, action=None, n=0):
            out.append({"id": f"{check}:{page or ''}:{n}", "check": check, "severity": severity, "fix": fix,
                        "page": page or "", "detail": detail, "action": action})

        inbound = {k: set() for k in pages}
        broken = {}
        for pg in allp:
            for l in links_in(pg["body"]):
                key = clean_title(l).lower()
                if key in pages:
                    if pages[key].stem != pg["title"]:
                        inbound[key].add(pg["title"])
                elif key and key not in SPECIAL:
                    broken.setdefault(clean_title(l), set()).add(pg["title"])
            for r in page_relations(pg["meta"]):
                inbound.setdefault(str(r["to"]).lower(), set()).add(pg["title"])
        for tgt, refs in sorted(broken.items()):
            add("broken link", "warning", "AUTO", tgt, "linked from " + ", ".join(f"[[{r}]]" for r in sorted(refs)) + " — fix: create a stub page",
                {"do": "stub", "target": tgt, "refs": sorted(refs)})
        types = relation_types(cfg)
        for pg in allp:
            for k, r in enumerate(page_relations(pg["meta"])):
                if r["type"] not in types or not vault.find(str(r["to"])):
                    why = "type not in relation_types" if r["type"] not in types else "target page is gone"
                    add("broken typed link", "error", "AUTO", pg["title"], f"—{r['type']}→ [[{r['to']}]]: {why} — fix: remove the link",
                        {"do": "drop-relation", "page": pg["title"], "type": r["type"], "to": str(r["to"])}, k)
        source_pages = {pg["title"].lower() for pg in allp if pg["meta"].get("type") == "source"}
        contra = contradicted_titles(allp)
        stale = int(cfg.get("stale_days") or 0)
        norm_groups = {}
        for pg in allp:
            m, title, typ = pg["meta"], pg["title"], pg["meta"].get("type")
            if title.lower() in SPECIAL or typ in ("lint", "index", "log", "overview", "timeline"):
                continue
            if not m.get("title") or not typ:
                add("frontmatter", "warning", "REVIEW", title, "missing title or type in the frontmatter")
            if typ in ("entity", "concept"):
                for k, s in enumerate(m.get("sources") or []):
                    if str(s).lower() not in source_pages:
                        add("unknown source", "warning", "AUTO", title, f"lists [[{s}]] as a source, but there is no such source page — fix: remove it",
                            {"do": "drop-source", "page": title, "source": str(s)}, k)
                body, broken_refs = normalize_citations(pg["body"])
                if body.strip() != pg["body"].strip() or broken_refs:
                    add("citations", "info", "AUTO", title, "footnotes out of order, duplicated or unused" +
                        (f"; markers without a definition: {', '.join('[^' + b + ']' for b in broken_refs)}" if broken_refs else "") + " — fix: renumber",
                        {"do": "fix-citations", "page": title})
                cs = citation_stats(pg["body"], [s for s in (m.get("sources") or [])])
                if cs["claims"] and cs["coverage"] < 0.5:
                    add("uncited claims", "info", "REVIEW", title,
                        f"{cs['claims'] - cs['cited']} of {cs['claims']} paragraphs have no citation, e.g. “{cs['uncited'][0]}”" if cs["uncited"] else "")
                if cs["bad_defs"]:
                    add("citation target", "warning", "REVIEW", title, "footnotes point to pages that are not sources of this page: " + ", ".join(cs["bad_defs"][:3]))
            conf, why = page_confidence(m, pg["body"], title.lower() in contra, stale)
            if conf == "low":
                add("low confidence", "info", "REVIEW", title, f"{why} — add another source about it")
            for k, (line, why) in enumerate(bad_event_lines(pg["body"])):
                fixable = why.startswith("not in ISO form")
                add("timeline date", "warning" if not fixable else "info", "AUTO" if fixable else "REVIEW", title,
                    f"`{line[:80]}` — {why}" + (" — fix: rewrite the date" if fixable else " — fix the date or remove the line"),
                    {"do": "fix-timeline", "page": title} if fixable else None, k)
            if not m.get("summary") and typ != "topic":
                first = re.sub(r"\s+", " ", re.sub(r"(?m)^#.*$|\[\^[^\]]+\]|\[\[([^\]|]+)(\|[^\]]*)?\]\]", lambda mm: mm.group(1) or "", pg["body"])).strip()
                sent = re.split(r"(?<=[.!?])\s", first, maxsplit=1)[0][:160] if first else ""
                add("missing summary", "warning", "SUGGEST" if sent else "REVIEW", title,
                    f"suggested: “{sent}”" if sent else "no summary and no text to suggest one from",
                    {"do": "set-summary", "page": title, "summary": sent} if sent else None)
            if not inbound.get(title.lower()) and typ not in ("source", "topic", "output"):
                add("orphan", "info", "REVIEW", title, "nothing links here — link it from a related page or a topic hub")
            if len(pg["body"].strip()) < 200 and str(m.get("stub", "")).lower() != "true":
                add("thin page", "info", "REVIEW", title, f"only {len(pg['body'].strip())} characters")
            try:
                age = (dt.date.today() - dt.date.fromisoformat(str(m.get("updated") or "")[:10])).days
            except ValueError:
                age = 0
            if stale and age > stale and typ in ("entity", "concept"):
                add("stale", "info", "REVIEW", title, f"not updated for {age} days")
            key = re.sub(r"[^a-z0-9]", "", title.lower())
            key = key[:-1] if key.endswith("s") and len(key) > 4 else key
            norm_groups.setdefault(key, []).append(title)
        for k, group in norm_groups.items():
            if len(group) > 1:
                add("possible duplicates", "warning", "REVIEW", group[0], "pages with nearly the same title: " + ", ".join(f"[[{g}]]" for g in sorted(group)))
        pending = [x.relative_to(vault.root).as_posix() for x in vault.pending_raws()]
        if pending:
            add("not added yet", "info", "SUGGEST", "", f"{len(pending)} raw file(s) not ingested: " + ", ".join(f"`{x}`" for x in pending[:5]),
                {"do": "ingest-pending", "files": pending})
        cat = vault.wiki / "index.jsonl"
        if cat.exists():
            old = {}
            for line in cat.read_text("utf8").splitlines():
                try:
                    r = json.loads(line)
                    old[r["path"]] = r.get("sha256")
                except Exception:
                    continue
            now = {pg["path"].relative_to(vault.root).as_posix(): _sha(pg["path"]) for pg in allp}
            drift = [x for x in set(old) | set(now) if old.get(x) != now.get(x)]
            if drift:
                add("catalogue drift", "info", "AUTO", "", f"{len(drift)} page(s) changed outside wisewiki since index.jsonl was built — fix: rebuild it",
                    {"do": "rebuild-catalog"})
        use = page_usage(vault)
        if use["_answers"] >= 10:                              # enough answers to say something about usage
            never = sorted(pg["title"] for pg in vault.page_meta_all() if pg["meta"].get("type") in ("entity", "concept")
                           and pg["title"] not in use and str(pg["meta"].get("stub", "")).lower() != "true")
            if never:
                add("never used", "info", "REVIEW", "", f"{len(never)} page(s) were not read by any of the last {use['_answers']} answers: "
                    + ", ".join(f"[[{x}]]" for x in never[:8]) + (" …" if len(never) > 8 else "") + " — link them from related pages, or merge them")
        for title, changed, gone in stale_outputs(vault):
            add("output out of date", "info", "REVIEW", title,
                (f"{len(changed)} page(s) it was built from changed" if changed else "") + (" and " if changed and gone else "") +
                (f"{len(gone)} were removed" if gone else "") + " — rebuild it (↻ in the viewer, or `wisewiki.py output --rebuild`)")
        queued = list_proposals(vault)
        if queued:
            add("links to review", "info", "REVIEW", "", f"{len(queued)} proposed typed link(s) are waiting for review (🔗 in the viewer, or `wisewiki.py links`)")
        rank = {s: i for i, s in enumerate(LINT_SEVERITY)}
        out.sort(key=lambda f: (rank[f["severity"]], f["check"], f["page"].lower()))
        return out

    def apply_lint_fixes(self, ids="auto", log=print):
        """Apply AUTO fixes (ids="auto") or the chosen AUTO/SUGGEST findings from the last lint, as one undoable run."""
        vault = self.vault
        f = vault.root / ".wisewiki" / "lint.json"
        if not f.exists():
            raise ValueError("run lint first")
        findings = json.loads(f.read_text("utf8")).get("findings") or []
        pick = [x for x in findings if x.get("action") and (x["fix"] == "AUTO" if ids == "auto" else x["id"] in set(ids or []))]
        pick = [x for x in pick if x["action"]["do"] != "ingest-pending"]          # that one runs as an ingest
        run = RunRecord(vault, "lint-fix", label=f"{len(pick)} lint fix(es)")
        prev, vault.recorder = getattr(vault, "recorder", None), run
        done, done_pages = [], set()
        try:
            for x in pick:
                a = x["action"]
                path = vault.find(a.get("page") or "") if a.get("page") else None
                if a["do"] == "stub" and not vault.find(a["target"]):
                    body = (f"# {a['target']}\n\n*Stub page created by lint — referenced from " + ", ".join(f"[[{r}]]" for r in a["refs"]) +
                            ". Ingest a source about this topic or ask a question to flesh it out.*\n")
                    vault.write_page(a["target"], "concept", body, {"summary": "Stub — needs content", "stub": True})
                elif a["do"] == "drop-relation" and path:
                    meta, body = vault.read_page(path)
                    rels = [r for r in page_relations(meta) if not (r["type"] == a["type"] and str(r["to"]) == a["to"])]
                    vault.write_page(path.stem, meta.get("type", "concept"), body, {"relations": rels or None}, path=path)
                    if not rels:
                        meta2, body2 = vault.read_page(path)
                        meta2.pop("relations", None)
                        path.write_text(dump_frontmatter(meta2) + "\n" + body2.strip() + "\n", "utf8")
                elif a["do"] == "drop-source" and path:
                    meta, body = vault.read_page(path)
                    meta["sources"] = [s for s in (meta.get("sources") or []) if str(s) != a["source"]]
                    path.write_text(dump_frontmatter(meta) + "\n" + body.strip() + "\n", "utf8")
                elif a["do"] == "fix-citations" and path:
                    meta, body = vault.read_page(path)
                    vault.write_page(path.stem, meta.get("type", "concept"), normalize_citations(body)[0], {}, path=path)
                elif a["do"] == "fix-timeline" and path:
                    meta, body = vault.read_page(path)
                    if "fix-timeline:" + path.stem in done_pages:
                        done.append(x["id"]); continue
                    done_pages.add("fix-timeline:" + path.stem)
                    vault.write_page(path.stem, meta.get("type", "concept"), normalize_timeline(body)[0], {}, path=path)
                elif a["do"] == "set-summary" and path:
                    meta, body = vault.read_page(path)
                    vault.write_page(path.stem, meta.get("type", "concept"), body, {"summary": a["summary"]}, path=path)
                elif a["do"] == "rebuild-catalog":
                    pass                                       # rebuilt below anyway
                else:
                    continue
                done.append(x["id"])
        finally:
            vault.recorder = prev
        vault.rebuild_index()
        rec = run.save("checked", {"created": [], "updated": []}) if run.pages else None
        if done:
            vault.log("lint-fix", f"{len(done)} fix(es)", "\n".join(f"- {x}" for x in done) + (f"\n- run: `{run.id}`" if rec else ""))
        log(f"  applied {len(done)} fix(es)" + (f" — undo with: wisewiki.py undo {run.id}" if rec else ""))
        return {"applied": done, "run": run.id if rec else None}

    def lint(self, fix=False, use_llm=False, log=print, llm=None, profile=None):
        """Health check. Writes wiki/lint report.md (for you) and .wisewiki/lint.json (for tools); report only, unless
        fix=True, which applies the AUTO fixes as one undoable run."""
        vault = self.vault
        all_pages = vault.page_meta_all()
        findings = self.lint_findings()
        fixed = None
        if fix and any(x["fix"] == "AUTO" for x in findings):
            (vault.root / ".wisewiki").mkdir(parents=True, exist_ok=True)
            (vault.root / ".wisewiki" / "lint.json").write_text(json.dumps({"findings": findings}, ensure_ascii=False), "utf8")
            fixed = self.apply_lint_fixes("auto", log)
            findings = self.lint_findings()
        counts = {s: sum(1 for x in findings if x["severity"] == s) for s in LINT_SEVERITY}
        by_fix = {c: sum(1 for x in findings if x["fix"] == c) for c in FIX_CLASSES}
        lines = ["# Lint report", "", f"Generated {stamp()} · {len(all_pages)} pages · {counts['error']} errors, {counts['warning']} warnings, "
                 f"{counts['info']} notes · fixes: {by_fix['AUTO']} automatic, {by_fix['SUGGEST']} suggested, {by_fix['REVIEW']} for review", "",
                 "*AUTO = code can fix it (`wisewiki.py lint --fix`, or **Apply** in the viewer) · SUGGEST = a ready fix to accept · "
                 "REVIEW = needs your judgement. Nothing is changed without you.*", ""]
        if fixed and fixed["applied"]:
            lines += [f"*Fixed {len(fixed['applied'])} issue(s) automatically" + (f" — undo with `wisewiki.py undo {fixed['run']}`" if fixed["run"] else "") + ".*", ""]
        for sev, head in (("error", "Errors"), ("warning", "Warnings"), ("info", "Notes")):
            items = [x for x in findings if x["severity"] == sev]
            lines.append(f"## {head} ({len(items)})")
            if not items:
                lines.append("- none ✓")
            for x in items:
                lines.append(f"- **{x['fix']}** · {x['check']}" + (f" · [[{x['page']}]]" if x["page"] else "") + (f": {x['detail']}" if x["detail"] else ""))
            lines.append("")
        use = page_usage(vault)
        top = sorted(((t_, u) for t_, u in use.items() if t_ != "_answers"), key=lambda kv: (-kv[1]["read"], kv[0]))[:10]
        if top:
            lines += [f"## Most used pages (by {use['_answers']} answers)", ""] + \
                     [f"- [[{t_}]] — read {u['read']}×, cited {u['cited']}×" for t_, u in top] + [""]
        llm_text = ""
        if use_llm and all_pages:
            log("  asking the LLM for a content health-check…")
            cfg = vault.config()
            router = Router(vault, override=llm, log=log, profile=profile, op="lint", label="lint --llm")
            router.size = sum(len(pg["body"]) for pg in all_pages)
            pages_for_llm = all_pages
            index = vault.index_text()
            if router.is_cloud("lint"):
                pages_for_llm = [pg for pg in all_pages if not is_private(cfg, pg["meta"])]
                index = public_index_text(vault, cfg)
                if len(pages_for_llm) < len(all_pages):
                    log(f"  {len(all_pages) - len(pages_for_llm)} private page(s) excluded from the cloud health-check")
            reader = router.provs[router.provider_for("lint")]
            n = min(len(pages_for_llm), 40 if not reader["cloud"] else 400)
            per = max(400, int(reader.get("max_source_chars") or cfg["max_source_chars"]) // max(1, n))
            excerpts = "\n\n".join(f"=== [[{pg['title']}]] ===\n{pg['body'][:per]}" for pg in pages_for_llm[:n])
            llm_text = router.chat("lint", SYS_EDITOR, LINT_PROMPT.format(index=index, excerpts=excerpts))
            lines += ["## The model's review (REVIEW — possible issues, not verified)", "", llm_text, ""]
            if router.report():
                log(f"  {router.report()}")
        report = "\n".join(lines)
        (vault.root / ".wisewiki").mkdir(parents=True, exist_ok=True)
        (vault.root / ".wisewiki" / "lint.json").write_text(json.dumps({"generated": stamp(), "pages": len(all_pages), "counts": counts,
                                                                       "fixes": by_fix, "findings": findings, "llm_review": llm_text},
                                                                      ensure_ascii=False, indent=1), "utf8")
        (vault.wiki / "lint report.md").write_text(dump_frontmatter({"title": "lint report", "type": "lint", "updated": today()}) + "\n" + report + "\n", "utf8")
        vault.rebuild_index()
        vault.log("lint", f"{counts['error']} errors, {counts['warning']} warnings, {counts['info']} notes", "- report: [[lint report]]")
        log(report)
        broken = [x for x in findings if x["check"] == "broken link"]
        _post_hook(vault, "post-lint", {"counts": counts, "fixes": by_fix, "findings": findings[:300], "fixed": fixed}, log)
        return {"broken": len(broken) + (sum(1 for i in (fixed or {}).get("applied", []) if i.startswith("broken link:"))),
                "orphans": sum(1 for x in findings if x["check"] == "orphan"),
                "pending": sum(len(x["action"]["files"]) for x in findings if x["check"] == "not added yet"),
                "report": "lint report", "counts": counts, "fixes": by_fix, "fixed": fixed,
                "findings": [{k: x[k] for k in ("id", "check", "severity", "fix", "page", "detail")} | {"can_apply": bool(x.get("action"))}
                             for x in findings[:300]]}


# ── function API: each call builds the service and runs the method ──

def lint_findings(vault, *args, **kwargs):
    """Every lint check, as findings: {id, check, severity, fix (AUTO | SUGGEST | REVIEW), page, detail, action}. (Same as Linter(vault).lint_findings.)"""
    return Linter(vault).lint_findings(*args, **kwargs)


def apply_lint_fixes(vault, *args, **kwargs):
    """Apply AUTO fixes (ids="auto") or the chosen AUTO/SUGGEST findings from the last lint, as one undoable run. (Same as Linter(vault).apply_lint_fixes.)"""
    return Linter(vault).apply_lint_fixes(*args, **kwargs)


def lint(vault, *args, **kwargs):
    """Health check. Writes wiki/lint report.md (for you) and .wisewiki/lint.json (for tools); report only, unless (Same as Linter(vault).lint.)"""
    return Linter(vault).lint(*args, **kwargs)
