"""wisewiki.relations: Typed relationships between pages, with a review queue."""

import json
import re
import time

from .config import DEFAULT_CONFIG, SPECIAL
from .prompts import RELATE_PROMPT, SYS_EDITOR
from .util import VaultService


# ───────────────────────────── typed relationships ─────────────────────────────
# The LLM only PROPOSES links ("A supports B, because …"). Code validates each proposal against the notebook's
# relationship types and pages, then applies it to the FROM page's frontmatter (`relations`), queues it for
# review, or drops it with a reason. Every proposal and decision is kept in .wisewiki/proposals/<run>.json.

CONFIDENCE = ("low", "medium", "high")


def relation_types(cfg):
    rt = cfg.get("relation_types") or DEFAULT_CONFIG["relation_types"]
    return rt if isinstance(rt, dict) else {str(x): "" for x in rt}


def page_relations(meta):
    rels = meta.get("relations") or []
    return [r for r in rels if isinstance(r, dict) and r.get("type") and r.get("to")] if isinstance(rels, list) else []


class Relations(VaultService):
    """Typed links between pages: proposals, checks and the review queue.

    Get one with vault.relations; the module-level functions below do the same for code written before the package."""

    def check_proposal(self, prop, cfg, scope=None):
        """Return (clean proposal, None) or (None, why it was rejected)."""
        vault = self.vault
        types = relation_types(cfg)
        a, b = vault.find(str(prop.get("from") or "")), vault.find(str(prop.get("to") or ""))
        typ = str(prop.get("type") or "").strip().lower().replace(" ", "_").replace("-", "_")
        if not a:
            return None, f"no page called [[{prop.get('from')}]]"
        if not b:
            return None, f"no page called [[{prop.get('to')}]]"
        if a == b:
            return None, "links a page to itself"
        if typ not in types:
            return None, f"'{prop.get('type')}' is not an allowed type ({', '.join(types)})"
        if a.stem.lower() in SPECIAL or b.stem.lower() in SPECIAL:
            return None, "index and log pages are not linked"
        if scope and a.stem not in scope and b.stem not in scope:
            return None, "neither end is the source or a page written from it"
        conf = str(prop.get("confidence") or "medium").lower()
        conf = conf if conf in CONFIDENCE else "medium"
        if any(r["type"] == typ and str(r["to"]).lower() == b.stem.lower() for r in page_relations(vault.read_page(a)[0])):
            return None, "already linked"
        return {"from": a.stem, "type": typ, "to": b.stem, "evidence": str(prop.get("evidence") or ""),
                "reason": str(prop.get("reason") or "")[:300], "confidence": conf}, None

    def apply_relation(self, prop):
        """Add a checked relationship to the FROM page's frontmatter (idempotent)."""
        vault = self.vault
        path = vault.find(prop["from"])
        meta, body = vault.read_page(path)
        rels = page_relations(meta)
        if any(r["type"] == prop["type"] and str(r["to"]).lower() == prop["to"].lower() for r in rels):
            return False
        rels.append({"type": prop["type"], "to": prop["to"], "evidence": prop.get("evidence", ""), "confidence": prop.get("confidence", "medium")})
        vault.write_page(meta.get("title") or path.stem, meta.get("type", "concept"), body, {"relations": rels}, path=path)
        return True

    def _proposals_file(self, run_id):
        vault = self.vault
        if not re.match(r"^run-[\w-]+$", str(run_id)):
            raise ValueError("bad run id")
        return vault.root / ".wisewiki" / "proposals" / f"{run_id}.json"

    def propose_relations(self, router, run_id, source, touched, text, log=print):
        """One LLM call → proposals → checked → applied / queued / rejected. Returns counts."""
        vault = self.vault
        from .search import keyword_hits   # local import avoids a circular import
        cfg = vault.config()
        mode = cfg.get("relations", "auto")
        if mode == "off":
            return {}
        scope = {source, *touched}
        hits = [h for h in keyword_hits(vault, source + " " + text[:3000], n=15) if h not in scope]
        def line(t):
            pth = vault.find(t)
            return f"- [[{t}]] — {str(vault.read_page(pth)[0].get('summary') or '').strip()[:160]}" if pth else ""
        types = relation_types(cfg)
        try:
            out = router.json("relate", SYS_EDITOR, RELATE_PROMPT.format(
                types="\n".join(f"- {k}: {v}" for k, v in types.items()), source=source,
                touched="\n".join(filter(None, map(line, touched))) or "(none)", neighbours="\n".join(filter(None, map(line, hits))) or "(none)",
                k=min(12, 2 + 2 * len(touched)), text=text[:6000]))
        except Exception as e:
            log(f"  ⚠ relationship proposals skipped: {e}")
            return {"error": str(e)}
        items = []
        for prop in (out.get("relations") or [])[:20] if isinstance(out, dict) else []:
            if not isinstance(prop, dict):
                continue
            clean, why = self.check_proposal({**prop, "evidence": source}, cfg, scope)
            if not clean:
                items.append({**{k: prop.get(k) for k in ("from", "type", "to", "reason", "confidence")}, "status": "invalid", "why": why})
                continue
            if any(i.get("status") != "invalid" and (i["from"], i["type"], i["to"]) == (clean["from"], clean["type"], clean["to"]) for i in items):
                continue
            auto = mode == "auto" and clean["confidence"] in ("high", "medium")
            if auto:
                self.apply_relation(clean)
            items.append({**clean, "status": "applied" if auto else "queued"})
        f = self._proposals_file(run_id)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"run": run_id, "source": source, "created": time.time(), "items": items}, ensure_ascii=False, indent=1), "utf8")
        counts = {s: sum(1 for i in items if i["status"] == s) for s in ("applied", "queued", "invalid")}
        log(f"  🔗 relationships: {counts['applied']} added, {counts['queued']} waiting for review, {counts['invalid']} rejected by the checks")
        for i in items:
            if i["status"] == "invalid":
                log(f"    ✗ {i.get('from')} —{i.get('type')}→ {i.get('to')}: {i['why']}")
        return counts

    def list_proposals(self, status="queued"):
        vault = self.vault
        d = vault.root / ".wisewiki" / "proposals"
        out = []
        if d.exists():
            for f in sorted(d.glob("run-*.json"), reverse=True):
                try:
                    rec = json.loads(f.read_text("utf8"))
                except Exception:
                    continue
                for i, it in enumerate(rec.get("items") or []):
                    if status in (None, "all") or it.get("status") == status:
                        out.append({**it, "run": rec["run"], "idx": i, "source": rec.get("source")})
        return out

    def decide_proposal(self, run_id, idx, accept):
        """Accept (check again, then apply) or reject a queued proposal."""
        vault = self.vault
        f = self._proposals_file(run_id)
        if not f.exists():
            raise ValueError("no such proposal")
        rec = json.loads(f.read_text("utf8"))
        items = rec.get("items") or []
        if not 0 <= int(idx) < len(items):
            raise ValueError("no such proposal")
        it = items[int(idx)]
        if it.get("status") != "queued":
            raise ValueError(f"this proposal is already {it.get('status')}")
        if accept:
            clean, why = self.check_proposal(it, vault.config())
            if not clean:
                it.update(status="invalid", why=why)
            else:
                self.apply_relation(clean)
                it["status"] = "accepted"
                vault.rebuild_index()
        else:
            it["status"] = "rejected"
        it["decided"] = time.time()
        f.write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf8")
        return it


# ── function API: each call builds the service and runs the method ──

def check_proposal(vault, *args, **kwargs):
    """Return (clean proposal, None) or (None, why it was rejected). (Same as Relations(vault).check_proposal.)"""
    return Relations(vault).check_proposal(*args, **kwargs)


def apply_relation(vault, *args, **kwargs):
    """Add a checked relationship to the FROM page's frontmatter (idempotent). (Same as Relations(vault).apply_relation.)"""
    return Relations(vault).apply_relation(*args, **kwargs)


def _proposals_file(vault, *args, **kwargs):
    """See Relations._proposals_file. (Same as Relations(vault)._proposals_file.)"""
    return Relations(vault)._proposals_file(*args, **kwargs)


def propose_relations(vault, *args, **kwargs):
    """One LLM call → proposals → checked → applied / queued / rejected. Returns counts. (Same as Relations(vault).propose_relations.)"""
    return Relations(vault).propose_relations(*args, **kwargs)


def list_proposals(vault, *args, **kwargs):
    """See Relations.list_proposals. (Same as Relations(vault).list_proposals.)"""
    return Relations(vault).list_proposals(*args, **kwargs)


def decide_proposal(vault, *args, **kwargs):
    """Accept (check again, then apply) or reject a queued proposal. (Same as Relations(vault).decide_proposal.)"""
    return Relations(vault).decide_proposal(*args, **kwargs)
