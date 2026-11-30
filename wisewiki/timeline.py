"""wisewiki.timeline: Dated events on pages and the wiki timeline."""

import datetime as dt
import re

from .config import WIKILINK_RE
from .util import FN_DEF, FN_REF, clean_title, links_in, today
from .util import VaultService


# ───────────────────────────── timeline ─────────────────────────────
# Dated events live in a page's own "## Timeline" section (one bullet per event: "- 2023-04-04: what happened[^1]").
# That section is the single source of truth: code normalizes and checks it on every write, and builds
# wiki/timeline.md, the topic hubs' timelines, index.jsonl and the viewer's timeline from it.

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
TIMELINE_HEAD = re.compile(r"(?im)^##[ \t]+timeline[ \t]*$")
EVENT_LINE = re.compile(r"^(\s*[-*+]\s+)\**([^:*\n]{3,32}?)\**\s*(?::|—|–|\s-\s)\s*(.+)$")


def parse_event_date(s):
    """'2023', '2023-04', '2023-04-05', '2023/4/5', 'April 2023', '5 April 2023', 'April 5, 2023' → (iso, '')
    or (None, why). Dates must exist on the calendar and fall between year 1 and 30 years from now."""
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(s or "").strip().strip(".").replace(" ", " "))
    y = m = d = None
    if (r := re.fullmatch(r"(\d{4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?", s)):
        y, m, d = int(r.group(1)), r.group(2) and int(r.group(2)), r.group(3) and int(r.group(3))
    elif (r := re.fullmatch(r"([A-Za-z]{3,9})\.?\s+(\d{4})", s)):
        m, y = MONTHS.get(r.group(1)[:3].lower()), int(r.group(2))
        if not m:
            return None, f"unknown month '{r.group(1)}'"
    elif (r := re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})", s)) or (r2 := re.fullmatch(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})", s)):
        if r:
            d, mon, y = int(r.group(1)), r.group(2), int(r.group(3))
        else:
            mon, d, y = r2.group(1), int(r2.group(2)), int(r2.group(3))
        m = MONTHS.get(mon[:3].lower())
        if not m:
            return None, f"unknown month '{mon}'"
    else:
        return None, f"'{s}' is not a date (use YYYY, YYYY-MM or YYYY-MM-DD)"
    if not 1 <= y <= dt.date.today().year + 30:
        return None, f"year {y} is out of range"
    if m is not None and not 1 <= m <= 12:
        return None, f"month {m} does not exist"
    if d is not None:
        try:
            dt.date(y, m, d)
        except ValueError:
            return None, f"{y}-{m:02d}-{d:02d} is not a real date"
        return f"{y:04d}-{m:02d}-{d:02d}", ""
    return (f"{y:04d}-{m:02d}" if m else f"{y:04d}"), ""


def _timeline_span(body):
    """(start, end) character span of the '## Timeline' section's lines (after the heading), or None."""
    h = TIMELINE_HEAD.search(body)
    if not h:
        return None
    nxt = re.compile(r"(?m)^(#{1,2}\s|\[\^[^\]\s]+\]:)").search(body, h.end())
    return h.end(), nxt.start() if nxt else len(body)


def normalize_timeline(body, source_title=None):
    """Check and tidy a page's Timeline section: dates to ISO form, impossible dates dropped, events sorted, and
    every event cited (an uncited event gets the source being ingested). Returns (body, events, dropped)."""
    span = _timeline_span(body)
    if not span:
        return body, [], []
    a, b = span
    keep, dropped, other = [], [], []
    need_def = False
    for line in body[a:b].splitlines():
        m = EVENT_LINE.match(line)
        if not m:
            if line.strip():
                other.append(line)
            continue
        iso, why = parse_event_date(m.group(2))
        if not iso:
            dropped.append({"line": line.strip(), "why": why})
            continue
        what = m.group(3).strip()
        if source_title and not FN_REF.search(what):
            what += "[^tl]"
            need_def = True
        keep.append((iso, f"- {iso}: {what}"))
    keep.sort(key=lambda x: x[0])
    section = "\n\n" + "\n".join(other + [l for _, l in keep]) + "\n\n" if keep or other else "\n"
    body = body[:a] + section + body[b:].lstrip("\n")
    if not keep and not other:                               # nothing left: drop the empty heading too
        body = TIMELINE_HEAD.sub("", body, count=1)
        body = re.sub(r"\n{3,}", "\n\n", body)
    if need_def and keep:
        body = body.rstrip() + f"\n\n[^tl]: [[{source_title}]]\n"
    return body, page_events(body), dropped


def page_events(body, title="", meta=None):
    """The events in a page's Timeline section: [{date, what, sources, page}] (invalid lines are left out)."""
    span = _timeline_span(body)
    if not span:
        return []
    defs = {m.group(1): [clean_title(x) for x in links_in(m.group(2))] for m in FN_DEF.finditer(body)}
    out = []
    for line in body[span[0]:span[1]].splitlines():
        m = EVENT_LINE.match(line)
        if not m:
            continue
        iso, _ = parse_event_date(m.group(2))
        if not iso:
            continue
        srcs = []
        for k in FN_REF.findall(m.group(3)):
            for s in defs.get(k, []):
                if s not in srcs:
                    srcs.append(s)
        what = FN_REF.sub("", m.group(3)).strip()
        out.append({"date": iso, "what": what, "sources": srcs, **({"page": title} if title else {})})
    return out


def bad_event_lines(body):
    """Timeline bullets whose date does not parse (e.g. edited by hand): [(line, why)]."""
    span = _timeline_span(body)
    out = []
    for line in (body[span[0]:span[1]].splitlines() if span else []):
        m = EVENT_LINE.match(line)
        if m:
            iso, why = parse_event_date(m.group(2))
            if not iso:
                out.append((line.strip(), why))
            elif iso != m.group(2).strip().strip("*"):
                out.append((line.strip(), f"not in ISO form (should be {iso})"))
    return out


def timeline_lines(events, link_pages=True):
    lines, year = [], None
    for e in events:
        y = e["date"][:4]
        if y != year:
            lines += ["", f"## {y}", ""]
            year = y
        pages = " · ".join(f"[[{p}]]" for p in e["pages"]) if link_pages else ""
        lines.append(f"- **{e['date']}** — {e['what']}" + (f" — {pages}" if pages else ""))
    return lines


class Timeline(VaultService):
    """Dated events across pages and the wiki/timeline.md page.

    Get one with vault.timeline; the module-level functions below do the same for code written before the package."""

    def all_events(self, topic=None, pages=None):
        """Every event in the notebook (or one topic), sorted by date, duplicates across pages merged."""
        vault = self.vault
        pages = pages if pages is not None else vault.page_meta_all()
        merged = {}
        for pg in pages:
            m = pg["meta"]
            if m.get("type") in ("topic",) or (topic and topic.lower() not in [str(x).lower() for x in (m.get("topics") or [])]):
                continue
            for e in page_events(pg["body"], pg["title"]):
                key = (e["date"], re.sub(r"\W+", " ", WIKILINK_RE.sub(lambda mm: mm.group(1), e["what"])).strip().lower())
                if key in merged:
                    x = merged[key]
                    x["pages"].append(pg["title"])
                    x["sources"] += [s for s in e["sources"] if s not in x["sources"]]
                else:
                    merged[key] = {"date": e["date"], "what": e["what"], "sources": e["sources"], "pages": [pg["title"]],
                                   "path": pg["path"].relative_to(vault.root).as_posix(), "topics": [str(x) for x in (m.get("topics") or [])]}
        return sorted(merged.values(), key=lambda e: (e["date"], e["what"].lower()))

    def write_timeline(self, pages=None):
        """wiki/timeline.md — every dated event in the notebook, rebuilt by code."""
        vault = self.vault
        events = self.all_events(pages=pages)
        body = ["---", 'title: "timeline"', "type: timeline", f"updated: {today()}", "---", "", "# Timeline", "",
                f"Every dated event in this notebook ({len(events)}), taken from the **Timeline** section of each page and rebuilt by "
                "wisewiki after every change. Edit a page's Timeline section to change an entry; see also [[index]]."]
        body += timeline_lines(events) if events else ["", "*No dated events yet. Pages get a Timeline section when their sources give dates.*"]
        f = vault.wiki / "timeline.md"
        text = "\n".join(body) + "\n"
        old = f.read_text("utf8") if f.exists() else ""
        if re.sub(r"(?m)^updated: .*$", "", old) != re.sub(r"(?m)^updated: .*$", "", text):
            f.write_text(text, "utf8")
        return events


# ── function API: each call builds the service and runs the method ──

def all_events(vault, *args, **kwargs):
    """Every event in the notebook (or one topic), sorted by date, duplicates across pages merged. (Same as Timeline(vault).all_events.)"""
    return Timeline(vault).all_events(*args, **kwargs)


def write_timeline(vault, *args, **kwargs):
    """wiki/timeline.md — every dated event in the notebook, rebuilt by code. (Same as Timeline(vault).write_timeline.)"""
    return Timeline(vault).write_timeline(*args, **kwargs)
