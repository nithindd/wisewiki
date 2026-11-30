"""wisewiki.quality: Citations, page confidence and contradictions, computed by code."""

import datetime as dt
import re

from .config import WIKILINK_RE
from .util import FN_DEF, FN_REF, clean_title, links_in
from .relations import page_relations


def normalize_citations(body):
    """Renumber footnotes 1..n in order of first use, merge duplicate definitions (same source), drop unused ones,
    and gather the definitions at the very end. Returns (body, broken_refs)."""
    defs = {}
    for m in FN_DEF.finditer(body):
        defs.setdefault(m.group(1), m.group(2).strip())
    text = FN_DEF.sub("", body)
    order, by_target, mapping = [], {}, {}
    for m in FN_REF.finditer(text):
        lab = m.group(1)
        if lab in mapping or lab not in defs:
            continue
        tgt = defs[lab]
        key = tgt.lower()
        if key not in by_target:
            order.append(tgt)
            by_target[key] = str(len(order))
        mapping[lab] = by_target[key]
    broken = sorted({m.group(1) for m in FN_REF.finditer(text) if m.group(1) not in defs})
    text = FN_REF.sub(lambda m: f"[^{mapping[m.group(1)]}]" if m.group(1) in mapping else m.group(0), text)
    text = re.sub(r"\n{3,}", "\n\n", text).rstrip()
    if order:
        text += "\n\n" + "\n".join(f"[^{i}]: {tgt}" for i, tgt in enumerate(order, 1))
    return text + "\n", broken


def citation_stats(body, source_titles=()):
    """How much of a page is backed by footnote citations. A 'claim' is a paragraph or bullet of 12+ words outside
    the Sources section. Returns {claims, cited, coverage, uncited (snippets), bad_defs (not a source page)}."""
    defs = {m.group(1): m.group(2) for m in FN_DEF.finditer(body)}
    known = {s.lower() for s in source_titles}
    bad = sorted({d for d in defs.values() if (lambda ls: not ls or not any(clean_title(x).lower() in known for x in ls))(links_in(d))}) if known else []
    claims = cited = 0
    uncited = []
    in_sources = in_code = False
    for block in re.split(r"\n\s*\n|\n(?=\s*[-*+]\s|\s*\d+[.)]\s)", FN_DEF.sub("", body)):
        b = block.strip()
        if b.startswith("```"):
            in_code = not in_code if b.count("```") % 2 else in_code
            continue
        if in_code or not b:
            continue
        if b.startswith("#"):
            in_sources = bool(re.match(r"^#+\s*(sources|related pages|pages consulted)\b", b, re.I))
            b = "\n".join(b.splitlines()[1:]).strip()
            if not b:
                continue
        if in_sources or b.startswith(">") or b.startswith("|"):
            continue
        words = len(re.findall(r"\w+", WIKILINK_RE.sub(lambda m: m.group(1), b)))
        if words < 12:
            continue
        claims += 1
        if FN_REF.search(b):
            cited += 1
        elif len(uncited) < 5:
            uncited.append(re.sub(r"\s+", " ", b)[:90])
    return {"claims": claims, "cited": cited, "coverage": round(cited / claims, 2) if claims else 1.0,
            "uncited": uncited, "bad_defs": bad}


def drop_citations(body, gone):
    """Remove footnotes that cite only deleted sources (their markers too), then renumber the rest."""
    gone = {str(g).lower() for g in gone}
    dead = set()
    for m in FN_DEF.finditer(body):
        targets = [clean_title(x).lower() for x in links_in(m.group(2))]
        if targets and all(x in gone for x in targets):
            dead.add(m.group(1))
    if not dead:
        return body
    body = FN_DEF.sub(lambda m: "" if m.group(1) in dead else m.group(0), body)
    body = FN_REF.sub(lambda m: "" if m.group(1) in dead else m.group(0), body)
    return normalize_citations(re.sub(r"\n{3,}", "\n\n", body))[0]


CONF_LEVELS = ("low", "medium", "high")


def page_confidence(meta, body, contradicted=False, stale_days=365):
    """Confidence of an entity / concept / analysis page, computed by code (never asked of the model):
    3+ independent sources = high, 2 = medium, 0-1 = low; a contradiction or not being updated for
    stale_days lowers it one level. Returns (level or None, why)."""
    if meta.get("type") not in ("entity", "concept", "analysis") or str(meta.get("stub", "")).lower() == "true" or meta.get("verdict"):
        return None, ""                     # a thesis page carries its own, code-checked verdict instead
    n = len({str(s).lower() for s in (meta.get("sources") or [])})
    level = 2 if n >= 3 else 1 if n == 2 else 0
    why = [f"{n} source{'s' if n != 1 else ''}"]
    if contradicted or "[!warning] contradiction" in body.lower():
        level, why = max(0, level - 1), why + ["contradicted"]
    try:
        age = (dt.date.today() - dt.date.fromisoformat(str(meta.get("updated") or meta.get("created") or "")[:10])).days
    except ValueError:
        age = 0
    if stale_days and age > int(stale_days):
        level, why = max(0, level - 1), why + [f"not updated for {age} days"]
    return CONF_LEVELS[level], ", ".join(why)


def contradicted_titles(pages_meta):
    out = set()
    for pg in pages_meta:
        for r in page_relations(pg["meta"]):
            if r["type"] == "contradicts":
                out.add(pg["title"].lower())
                out.add(str(r["to"]).lower())
    return out
