"""wisewiki.retraction: Removing a source and what was built from it."""

import re

from .config import SPECIAL
from .util import clean_title, dump_frontmatter, links_in, today
from .quality import drop_citations
from .topic_ops import update_topic_hub
from .ingestion import RunRecord
from .outputs import output_record
from .util import VaultService


# ───────────────────────────── retract ─────────────────────────────


class Retractor(VaultService):
    """Removes a source and everything built only from it, as one undoable run.

    Get one with vault.retractor; the module-level functions below do the same for code written before the package."""

    def retract(self, source, apply=False, log=print):
        """Remove one source and everything that rests only on it. Dry run unless apply=True; applying is one undoable run.
        - the source page and its raw file are removed;
        - pages that cite it lose that citation (footnotes, Sources list, frontmatter);
        - entity/concept pages left with no source at all are removed;
        - answers and outputs that used it are listed (outputs become 'out of date')."""
        vault = self.vault
        sp = vault.find(source)
        if not sp and (vault.root / str(source)).is_file():                  # a raw path
            raw = str(source)
            sp = next((pg["path"] for pg in vault.page_meta_all() if pg["meta"].get("type") == "source" and pg["meta"].get("raw") == raw), None)
        if not sp:
            raise ValueError(f"no source page '{source}'")
        smeta, _ = vault.read_page(sp)
        if smeta.get("type") != "source":
            raise ValueError(f"[[{sp.stem}]] is not a source page")
        title = sp.stem
        raw = smeta.get("raw") or ""
        tl = title.lower()
        strip, remove, mentions = [], [], []
        for pg in vault.page_meta_all():
            if pg["path"] == sp or pg["title"].lower() in SPECIAL:
                continue
            m = pg["meta"]
            srcs = [str(s) for s in (m.get("sources") or [])]
            cites = tl in [s.lower() for s in srcs] or tl in [clean_title(l).lower() for l in links_in(pg["body"])]
            if not cites:
                continue
            rest = [s for s in srcs if s.lower() != tl]
            if m.get("type") in ("entity", "concept") and srcs and not rest:
                remove.append(pg["title"])
            elif m.get("type") in ("entity", "concept", "source"):
                strip.append(pg["title"])
            else:
                mentions.append(pg["title"])
        outputs = [t_ for t_, rec in (output_record(vault) or {}).items() if title in (rec.get("from") or {})]
        plan = {"source": title, "raw": raw, "strip": strip, "remove": remove, "mentions": mentions, "outputs": outputs}
        if not apply:
            return {**plan, "applied": False}
        run = RunRecord(vault, "retract", label=title)
        prev, vault.recorder = getattr(vault, "recorder", None), run
        try:
            for t_ in strip:
                p_ = vault.find(t_)
                meta, body = vault.read_page(p_)
                run.touch(p_)
                meta["sources"] = [s for s in (meta.get("sources") or []) if str(s).lower() != tl]
                if not meta["sources"]:
                    meta.pop("sources")
                body = re.sub(rf"(?m)^\s*[-*]\s*\[\[{re.escape(title)}(\|[^\]]*)?\]\]\s*$\n?", "", body)
                body = drop_citations(body, [title])
                meta["updated"] = today()
                p_.write_text(dump_frontmatter(meta) + "\n" + body.strip() + "\n", "utf8")
            for t_ in remove + [title]:
                p_ = vault.find(t_)
                if p_:
                    run.touch(p_)
                    p_.unlink()
            if raw and (vault.root / raw).is_file():
                run.touch(vault.root / raw)
                (vault.root / raw).unlink()
        finally:
            vault.recorder = prev
        for tp in {str(t2) for pg in vault.page_meta_all() if pg["meta"].get("type") == "topic" for t2 in [pg["meta"].get("topic")] if t2}:
            update_topic_hub(vault, tp)
        vault.rebuild_index()
        run.save("checked", {"created": [], "updated": strip, "removed": remove + [title]})
        vault.log("retract", title, f"- removed: {', '.join(f'[[{x}]]' for x in remove + [title])}" + (f" and `{raw}`" if raw else "") +
                  f"\n- citation removed from: {', '.join(f'[[{x}]]' for x in strip) or '—'}\n- run: `{run.id}` (undo restores everything)")
        log(f"✓ retracted [[{title}]]: {len(remove)} page(s) removed, {len(strip)} page(s) lost the citation — undo: wisewiki.py undo {run.id}")
        return {**plan, "applied": True, "run": run.id}


# ── function API: each call builds the service and runs the method ──

def retract(vault, *args, **kwargs):
    """Remove one source and everything that rests only on it. Dry run unless apply=True; applying is one undoable run. (Same as Retractor(vault).retract.)"""
    return Retractor(vault).retract(*args, **kwargs)
