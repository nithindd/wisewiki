"""wisewiki.outputs: Outputs: reports, study guides, glossaries, comparisons, slides, timelines."""

import json
import re

from .config import SPECIAL, WIKILINK_RE
from .util import FN_DEF, _sha, _topic_terms, clean_title, resolve_ref, stamp
from .routing import Router
from .privacy import private_titles
from .prompts import SELECT_PROMPT, SYS_EDITOR
from .search import keyword_hits
from .timeline import all_events, timeline_lines
from .hooks import _post_hook
from .topic_ops import update_topic_hub
from .answering import relevant_index
from .ingestion import RunRecord
from .util import VaultService


# ───────────────────────────── outputs ─────────────────────────────
# Reports, study guides, glossaries, comparisons, slides and timelines built ONLY from the wiki's own pages, checked
# by code (every link resolves, claims cite pages, structure per kind), and filed back into wiki/outputs/ as one
# undoable run each — so the next output can build on them. Lint notices when the pages they came from change.

OUTPUT_KINDS = {
    "report": ("report", "# <title>\n## Summary (3-5 sentences)\n## <one section per theme, as many as the pages support>\n"
               "## Where the pages disagree (skip if they don't)\n## Gaps and open questions"),
    "study-guide": ("study guide", "# <title>\n## Key ideas (5-10 bullets)\n## Terms to know (bullets: **term** — meaning)\n"
                    "## How it fits together (a short paragraph)\n## Check yourself (8-12 numbered questions; after each, an indented\n"
                    "line '   - Answer: … [[Page]]')"),
    "glossary": ("glossary", "# <title>\nOne bullet per term, as many as the pages support:\n- **Term** — one-sentence definition [[Page]]"),
    "comparison": ("comparison", "# <title>\n## At a glance (a markdown table: first column = dimension, then ONE COLUMN PER ITEM: {items};\n"
                   "every cell cites a [[Page]])\n## Where they differ\n## Where they are alike\n## When to choose which"),
    "slides": ("slide deck", "Marp markdown slides. Separate slides with a line containing only ---.\n"
               "Slide 1: '# <title>' and a one-line subtitle. Then 6-12 slides, each starting with '## <heading>' and at most\n"
               "5 short bullets, each citing a [[Page]]. Do not write a sources slide (it is added for you)."),
    "timeline": ("timeline", ""),
}
OUTPUT_PROMPT = """Write a {kind} about: {subject}

Use ONLY the wiki pages below. Every bullet, table row and paragraph that states a fact must cite at least one of
them with a [[Page Title]] wikilink (titles exactly as given). Do not add outside facts; when the pages do not cover
something, say so under gaps or open questions instead of guessing.

FORMAT:
{format}

PAGES:
{pages}"""


def _claim_lines(body, skip_heads=("gaps", "open questions", "sources", "built from", "how it was built")):
    """(line, cited?) for every fact-stating line: bullets, table rows and paragraphs of 6+ words outside skipped sections."""
    out, skip, fence = [], False, False
    lines = body.splitlines()
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("```"):
            fence = not fence; continue
        if fence or not s or s == "---":
            continue
        if s.startswith("#"):
            skip = any(h in s.lower() for h in skip_heads); continue
        if skip or s.startswith(">") or re.match(r"^\|?\s*:?-{3,}", s):
            continue
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{3,}", lines[i + 1]):
            continue                                       # a table's header row
        if s.endswith("?"):
            continue                                       # a question (study guides) states no fact
        if len(re.sub(r"\[\[[^\]]+\]\]", "x", s).split()) < 6:
            continue
        out.append((s, bool(WIKILINK_RE.search(s))))
    return out


def _shape_glossary(body, title):
    """Glossary entries sorted A–Z by code, duplicates merged, uncited terms dropped."""
    entries, dropped = {}, []
    for line in body.splitlines():
        m = re.match(r"^\s*[-*]\s+\*\*(.+?)\*\*\s*[—–:-]\s*(.+)$", line)
        if not m:
            continue
        term, text = m.group(1).strip(), m.group(2).strip()
        if not WIKILINK_RE.search(text):
            dropped.append(term); continue
        entries.setdefault(term.lower(), (term, text))
    letters, out = None, [f"# {title}"]
    for _, (term, text) in sorted(entries.items()):
        if term[0].upper() != letters:
            letters = term[0].upper()
            out += ["", f"## {letters}", ""]
        out.append(f"- **{term}** — {text}")
    return "\n".join(out).strip() + "\n", dropped


def _shape_slides(body, title, chosen, max_bullets=6):
    """Marp deck: slide breaks normalized, overlong slides split, a sources slide added by code."""
    body = re.sub(r"(?m)^---\s*$", "\n---\n", body)
    slides = [s.strip() for s in re.split(r"\n\s*---\s*\n", body) if s.strip()]
    if not slides or not slides[0].lstrip().startswith("# "):
        slides.insert(0, f"# {title}")
    else:
        slides[0] = re.sub(r"\A\s*#\s.*", f"# {title}", slides[0], count=1)
    out, split = [], 0
    for s in slides:
        lines = s.splitlines()
        head = lines[0] if lines and lines[0].startswith("#") else ""
        rest = lines[1:] if head else lines
        bullets = [l for l in rest if re.match(r"^\s*[-*]\s", l)]
        if len(bullets) <= max_bullets:
            out.append(s); continue
        other = [l for l in rest if l not in bullets]
        for k in range(0, len(bullets), max_bullets):
            part = bullets[k:k + max_bullets]
            out.append("\n".join(([head + (" (cont.)" if k else ""), ""] if head else []) + ([l for l in other if l.strip()] + [""] if not k and any(l.strip() for l in other) else []) + part))
            split += 1 if k else 0
    out.append("## Sources\n\nBuilt from these wiki pages:\n\n" + "\n".join(f"- [[{c}]]" for c in chosen[:14]) +
               (f"\n- …and {len(chosen) - 14} more" if len(chosen) > 14 else ""))
    return "\n\n---\n\n".join(out) + "\n", len(out), split


PROFILE_STRICTNESS = {"local": 0, "auto": 1, "hybrid": 2, "cloud": 3}


class Outputs(VaultService):
    """Reports, study guides, glossaries, comparisons, slides and timelines built from pages.

    Get one with vault.outputs; the module-level functions below do the same for code written before the package."""

    def check_output(self, kind, body, chosen, items=()):
        """Code's checks on a generated output. Returns (body, checks, stats). Unresolvable links become plain text."""
        vault = self.vault
        checks, stats = [], {}
        add = lambda name, ok, detail="", level="warn": checks.append({"check": name, "ok": bool(ok), "level": level, "detail": detail})
        broken = []

        def fix(m):
            raw = m.group(1).strip()
            if raw.startswith("nb:"):
                if resolve_ref(vault, raw)[1]:
                    return m.group(0)
                broken.append(raw)
                return m.group(2)[1:] if m.group(2) else raw.rsplit("/", 1)[-1]
            target = clean_title(raw)
            if vault.find(target):
                return m.group(0)
            broken.append(target)
            return m.group(2)[1:] if m.group(2) else m.group(1)
        body = re.sub(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(\|[^\]]*)?\]\]", fix, body)
        add("every link points to an existing page", not broken,
            (f"{len(broken)} unknown link(s) turned into plain text: " + ", ".join(sorted(set(broken))[:5])) if broken else "all links resolve")
        ref_key = lambda r: r.strip().lower() if r.strip().startswith("nb:") else clean_title(r).lower()
        cited = {ref_key(m.group(1)) for m in WIKILINK_RE.finditer(body)}
        given = {c.lower() for c in chosen}
        extra = sorted(cited - given - SPECIAL)
        add("cites only the pages it was given", not extra, ", ".join(extra[:5]) if extra else f"{len(cited & given)} of {len(chosen)} pages cited")
        claims = _claim_lines(body)
        cov = round(sum(1 for _, c in claims if c) / len(claims), 2) if claims else 1.0
        stats["grounding"] = cov
        unc = [l for l, c in claims if not c]
        add("claims cite a page", cov >= 0.8, f"{int(cov * 100)}% of {len(claims)} claim lines cite a page" +
            (f"; e.g. “{unc[0][:90]}”" if unc else ""))
        if any(c.startswith("nb:") for c in chosen):          # a cross-notebook output should connect the notebooks
            multi = sum(1 for l, _ in claims if len({ref_key(m.group(1)) for m in WIKILINK_RE.finditer(l)}) >= 2)
            share = round(multi / len(claims), 2) if claims else 0
            stats["connected"] = share
            notebooks = {(c.split("/", 1)[0] if c.startswith("nb:") else "here") for c in cited & given}
            add("paragraphs connect at least two pages", share >= 0.5, f"{int(share * 100)}% of claim lines link two or more pages")
            add("draws on every notebook", len(notebooks) >= len({(c.split("/", 1)[0] if c.startswith("nb:") else "here") for c in chosen}),
                f"cites pages from {len(notebooks)} notebook(s)")
        if kind == "comparison":
            head = next((l for l in body.splitlines() if l.strip().startswith("|") and "---" not in l), "")
            missing = [i for i in items if i.lower() not in head.lower()]
            add("the table has a column per item", head and not missing, ("missing: " + ", ".join(missing)) if missing else "")
        if kind == "study-guide":
            n = len(re.findall(r"(?m)^\s*\d+[.)]\s", body.split("Check yourself", 1)[-1])) if "Check yourself" in body else 0
            stats["questions"] = n
            add("has self-test questions", n >= 5, f"{n} question(s)")
        return body, checks, stats

    def _output_pages(self, router, kind, subject, topic, k, items, log):
        """Which pages to build from: the topic's pages, the compared items, then the best matches for the subject."""
        vault = self.vault
        cfg = vault.config()
        allp = [pg for pg in vault.page_meta_all() if pg["title"].lower() not in SPECIAL
                and pg["meta"].get("type") not in ("output", "topic", "index", "log", "lint", "timeline")]
        chosen = []
        for it in items:
            p = vault.find(it)
            if not p:
                raise ValueError(f"there is no page for “{it}” yet — add a source about it first")
            chosen.append(p.stem)
        if topic:
            tl = topic.lower()
            tagged = [pg["title"] for pg in allp if tl in [str(x).lower() for x in (pg["meta"].get("topics") or [])]]
            if not tagged:
                raise ValueError(f"no pages are tagged with the topic “{topic}”")
            hits = keyword_hits(vault, subject, n=k * 2, topic=topic) if subject else []
            for x in hits + tagged:
                if x in tagged and x not in chosen:
                    chosen.append(x)
            return chosen[:k]
        hits = keyword_hits(vault, subject, n=k * 2)
        try:
            sel = router.json("select", SYS_EDITOR, SELECT_PROMPT.format(
                question=f"Write a {kind} about: {subject}", index=relevant_index(vault, subject, cfg, public=router.is_cloud("select")),
                hits=", ".join(hits) or "(none)", topic_note="", k=k))
        except Exception as e:
            log(f"  page selection failed ({e}); using keyword search")
            sel = {}
        for x in list(sel.get("pages") or []) + hits:
            p = vault.find(x)
            if p and p.stem.lower() not in SPECIAL and p.stem not in chosen and vault.read_page(p)[0].get("type") not in ("output", "topic"):
                chosen.append(p.stem)
            if len(chosen) >= k:
                break
        return chosen

    def _outputs_file(self):
        vault = self.vault
        return vault.root / ".wisewiki" / "outputs.json"

    def output_record(self, title=None):
        vault = self.vault
        f = self._outputs_file()
        data = json.loads(f.read_text("utf8")) if f.exists() else {}
        return data.get(title) if title else data

    def _cross_pages(self, slugs, subject, topic, k, log):
        """Pages from other notebooks for a cross-notebook output, as refs ('nb:slug/Title' or a local title)."""
        vault = self.vault
        lib = vault.library
        per = max(3, k // max(1, len(slugs)))
        refs = []
        for slug in slugs:
            v = lib.vault(slug)
            allp = {pg["title"]: pg for pg in v.page_meta_all() if pg["title"].lower() not in SPECIAL
                    and pg["meta"].get("type") not in ("output", "topic", "index", "log", "lint", "timeline")}
            if topic:
                pick = [t_ for t_, pg in allp.items() if topic.lower() in [str(x).lower() for x in (pg["meta"].get("topics") or [])]]
            else:
                pick = [h for h in keyword_hits(v, subject, n=per * 2) if h in allp]
            pick = pick[:per]
            log(f"  {lib.data()['notebooks'][slug]['name']}: {len(pick)} page(s)")
            refs += [(t_ if v.root == vault.root else f"nb:{slug}/{t_}") for t_ in pick]
        return refs

    def make_output(self, kind, subject="", topic=None, llm=None, log=print, profile=None, rebuild=None, from_notebooks=None):
        """Build an output from the wiki's own pages and file it into wiki/outputs/ as one undoable run."""
        vault = self.vault
        cfg = vault.config()
        if rebuild:
            rec = self.output_record(rebuild)
            if not rec:
                raise ValueError(f"“{rebuild}” is not an output built by wisewiki")
            kind, subject, topic = rec["kind"], rec["subject"], rec.get("topic") or None
            from_notebooks = rec.get("from_notebooks") or None
        slugs = []
        if from_notebooks:
            lib = vault.library
            if not lib:
                raise ValueError("reports across notebooks need the notebook library (start without --vault)")
            names = [x.strip() for x in (from_notebooks.split(",") if isinstance(from_notebooks, str) else from_notebooks) if str(x).strip()]
            for nm in names:
                s_ = lib.resolve(nm)
                if lib.data()["notebooks"][s_].get("archived"):
                    raise ValueError(f"the notebook “{nm}” is archived — restore it first")
                if s_ not in slugs:
                    slugs.append(s_)
            involved = [lib.vault(s_).config() for s_ in slugs] + [cfg]
            strict = min((c.get("profile") for c in involved if c.get("profile") in PROFILE_STRICTNESS), key=PROFILE_STRICTNESS.get, default=None)
            if strict and not profile and not llm:
                profile = strict
                log(f"  routing: {strict} — the strictest of the notebooks involved")
        kind = {"study": "study-guide", "guide": "study-guide", "compare": "comparison", "deck": "slides", "slide": "slides"}.get(kind, kind)
        if kind not in OUTPUT_KINDS:
            raise ValueError(f"unknown output '{kind}' — use one of: {', '.join(OUTPUT_KINDS)}")
        subject = " ".join(str(subject or "").split())
        topic = clean_title(topic) if topic else None
        if not subject and not topic:
            raise ValueError(f"what should the {OUTPUT_KINDS[kind][0]} be about? e.g. /{kind} gut health, or --topic Nutrition")
        items = []
        if kind == "comparison":
            items = [clean_title(x) for x in re.split(r"\s+(?:vs\.?|versus|and)\s+|\s*,\s*", subject, flags=re.I) if x.strip()]
            if len(items) < 2:
                raise ValueError("compare what? e.g. /compare RAG vs LLM Wiki")
        label = subject or topic
        name = OUTPUT_KINDS[kind][0]
        title = rebuild or clean_title(f"{name.capitalize()} — {label}"[:110])
        if not rebuild and vault.find(title):
            title = clean_title(f"{title} {stamp().replace(':', '')}")
        log(f"▶ {name}: {label}" + (f"  (topic: {topic})" if topic and subject else ""))
        router = Router(vault, override=llm, topic=topic, log=log, profile=profile, op="output", label=f"{name}: {label}")
        k = int(cfg.get("output_max_pages") or 25)
        checks, stats = [], {}
        if kind == "timeline":                                  # code only: no model, no cost
            evs = all_events(vault, topic)
            if subject:
                terms = _topic_terms(subject)
                evs = [e for e in evs if any(t_ in (e["what"] + " " + " ".join(e["pages"])).lower() for t_ in terms)]
            chosen = sorted({p_ for e in evs for p_ in e["pages"]})
            if not evs:
                raise ValueError("no dated events match — pages get a Timeline section when their sources give dates")
            body = "\n".join([f"# {title}", "", f"{len(evs)} dated event(s) from {len(chosen)} page(s), in order. Built by code from the "
                              "pages' Timeline sections — no model involved."] + timeline_lines(evs))
            checks.append({"check": "built from the pages' checked Timeline sections", "ok": True, "level": "warn", "detail": f"{len(evs)} event(s)"})
            stats["grounding"] = 1.0
        else:
            if slugs:
                if kind == "comparison":
                    raise ValueError("comparisons across notebooks are not supported yet — use a report")
                chosen = self._cross_pages(slugs, subject or topic, topic, k, log)
            else:
                chosen = self._output_pages(router, name, subject or topic, topic, k, items, log)
            if router.is_cloud("write"):
                hidden = set(private_titles(vault, cfg))
                for s_ in slugs:
                    v_ = vault.library.vault(s_)
                    hidden |= {(t_ if v_.root == vault.root else f"nb:{s_}/{t_}") for t_ in private_titles(v_, v_.config())}
                dropped = [c for c in chosen if c in hidden]
                chosen = [c for c in chosen if c not in hidden]
                if dropped:
                    log(f"  {len(dropped)} private page(s) left out of the cloud request")
            if not chosen:
                raise ValueError("no wiki pages match — add sources about it first")
            log(f"  building from {len(chosen)} page(s): " + ", ".join(f"[[{c}]]" for c in chosen[:12]) + (" …" if len(chosen) > 12 else ""))
            writer = router.provs[router.provider_for("write")]
            budget = max(1500, int(writer.get("max_source_chars") or cfg["max_source_chars"]) // max(1, len(chosen)))
            blocks = []
            for c in chosen:
                v_, p_ = resolve_ref(vault, c)
                _, b = v_.read_page(p_)
                blocks.append(f"=== [[{c}]] ===\n{FN_DEF.sub('', b)[:budget]}")
            router.size = sum(len(b) for b in blocks)
            raw = router.chat("write", SYS_EDITOR, OUTPUT_PROMPT.format(
                kind=name, subject=subject or f"the topic {topic}", format=OUTPUT_KINDS[kind][1].format(items=", ".join(items)) + (
                    "\n\nThese pages come from several notebooks. Copy the [[nb:…]] links exactly as given. Connect the notebooks: "
                    "each paragraph should link at least two pages, ideally from different notebooks." if slugs else ""),
                pages="\n\n".join(blocks)))
            body = re.sub(r"^```\w*\n|\n```\s*$", "", raw.strip())
            body = re.sub(r"\A---\n.*?\n---\n", "", body, flags=re.S).strip()
            if kind != "slides":
                body = re.sub(r"(?m)\A#\s.*$", f"# {title}", body) if body.startswith("# ") else f"# {title}\n\n{body}"
            body, checks, stats = self.check_output(kind, body, chosen, items)
            if kind == "glossary":
                body, dropped = _shape_glossary(body, title)
                stats["terms"] = body.count("\n- **")
                checks.append({"check": "glossary sorted A–Z, every term cited", "ok": not dropped, "level": "warn",
                               "detail": (f"dropped {len(dropped)} uncited term(s): " + ", ".join(dropped[:5])) if dropped else f"{stats['terms']} term(s)"})
            if kind == "slides":
                body, n, split = _shape_slides(body, title, chosen, int(cfg.get("slide_max_bullets") or 6))
                stats["slides"] = n
                checks.append({"check": f"at most {cfg.get('slide_max_bullets') or 6} bullets per slide", "ok": True, "level": "warn",
                               "detail": f"{n} slides" + (f"; split {split} overlong slide(s)" if split else "")})
            if kind != "slides":
                body = body.rstrip() + "\n\n## Built from\n\n" + "\n".join(f"- [[{c}]]" for c in chosen) + "\n"
        shas = {c: _sha(resolve_ref(vault, c)[1]) for c in chosen if resolve_ref(vault, c)[1]}
        meta = {"summary": f"{name.capitalize()} built from {len(chosen)} wiki page(s)" + (f" — {subject}" if subject else ""),
                "output": kind, "subject": subject, "built_from": chosen, "grounding": stats.get("grounding"), "built": stamp(),
                **({"topics": [topic]} if topic else {}), **({"marp": True, "paginate": True} if kind == "slides" else {}),
                **({"from_notebooks": [vault.library.data()["notebooks"][s_]["name"] for s_ in slugs]} if slugs else {})}
        run = RunRecord(vault, "output", label=title)
        prev, vault.recorder = getattr(vault, "recorder", None), run
        try:
            existing = vault.find(title) if rebuild else None
            vault.write_page(title, "output", body, meta, path=existing)
        finally:
            vault.recorder = prev
        if topic:
            update_topic_hub(vault, topic)
        vault.rebuild_index()
        run.save("checked", {"created": [] if rebuild else [title], "updated": [title] if rebuild else []}, checks)
        f = self._outputs_file()
        data = json.loads(f.read_text("utf8")) if f.exists() else {}
        data[title] = {"kind": kind, "subject": subject, "topic": topic or "", "built": stamp(), "from": shas, "run": run.id,
                       **({"from_notebooks": slugs} if slugs else {})}
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf8")
        vault.log("output", title, f"- {name} from {len(chosen)} page(s) · grounding {int((stats.get('grounding') or 0) * 100)}% · run `{run.id}`")
        usage = router.report() if kind != "timeline" else "no model used"
        log(f"✓ {name} filed as [[{title}]]" + (f"  ·  {usage}" if usage else ""))
        _post_hook(vault, "post-output", {"title": title, "kind": kind, "subject": subject, "pages": chosen, "checks": checks,
                                          "stats": stats, "run": run.id}, log)
        return {"title": title, "kind": kind, "subject": subject, "topic": topic or "", "pages": chosen, "checks": checks,
                "stats": stats, "run": run.id, "rebuilt": bool(rebuild), "usage": usage}

    def stale_outputs(self):
        """Outputs whose source pages changed or vanished since they were built: [(title, changed, gone)]."""
        vault = self.vault
        out = []
        for title, rec in (self.output_record() or {}).items():
            if not vault.find(title):
                continue
            changed, gone = [], []
            for pg, sha in (rec.get("from") or {}).items():
                p = resolve_ref(vault, pg)[1]
                if not p:
                    gone.append(pg)
                elif _sha(p) != sha:
                    changed.append(pg)
            if changed or gone:
                out.append((title, changed, gone))
        return out


# ── function API: each call builds the service and runs the method ──

def check_output(vault, *args, **kwargs):
    """Code's checks on a generated output. Returns (body, checks, stats). Unresolvable links become plain text. (Same as Outputs(vault).check_output.)"""
    return Outputs(vault).check_output(*args, **kwargs)


def _output_pages(vault, *args, **kwargs):
    """Which pages to build from: the topic's pages, the compared items, then the best matches for the subject. (Same as Outputs(vault)._output_pages.)"""
    return Outputs(vault)._output_pages(*args, **kwargs)


def _outputs_file(vault, *args, **kwargs):
    """See Outputs._outputs_file. (Same as Outputs(vault)._outputs_file.)"""
    return Outputs(vault)._outputs_file(*args, **kwargs)


def output_record(vault, *args, **kwargs):
    """See Outputs.output_record. (Same as Outputs(vault).output_record.)"""
    return Outputs(vault).output_record(*args, **kwargs)


def _cross_pages(vault, *args, **kwargs):
    """Pages from other notebooks for a cross-notebook output, as refs ('nb:slug/Title' or a local title). (Same as Outputs(vault)._cross_pages.)"""
    return Outputs(vault)._cross_pages(*args, **kwargs)


def make_output(vault, *args, **kwargs):
    """Build an output from the wiki's own pages and file it into wiki/outputs/ as one undoable run. (Same as Outputs(vault).make_output.)"""
    return Outputs(vault).make_output(*args, **kwargs)


def stale_outputs(vault, *args, **kwargs):
    """Outputs whose source pages changed or vanished since they were built: [(title, changed, gone)]. (Same as Outputs(vault).stale_outputs.)"""
    return Outputs(vault).stale_outputs(*args, **kwargs)
