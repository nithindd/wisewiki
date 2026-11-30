"""wisewiki.deep: Deep research and thesis mode: parallel rounds of searching."""

import datetime as dt
import json
import os
import threading
import time

from .config import SEARCH_PROVIDERS
from .util import _sha, _topic_terms, clean_title, parse_frontmatter, stamp
from .metering import Meter, SearchLimitError, search_block, search_warnings
from .readers import read_source
from .routing import Router
from .prompts import SYS_EDITOR
from .jobs import WRITE_LOCK
from .hooks import _post_hook
from .web import _prefilter_hit, _raw_state, _save_hit, norm_url
from .topic_ops import update_topic_hub
from .answering import query
from .ingestion import RunRecord, ingest
from .web_research import web_search
from .util import VaultService


# ───────────────────────────── deep research ─────────────────────────────
# Several angles searched in parallel, in rounds: each round reads what was found, names the gaps and searches
# again — until the time budget, source limit or cost cap is reached, or a round finds nothing new. Still only
# FINDS and SAVES sources; compiling them into pages is a separate, optional, checked step.

RESEARCH_ANGLES = {
    "academic": "peer-reviewed papers, systematic reviews, meta-analyses, university and institute sources",
    "technical": "how it works: mechanisms, methods, specifications, documentation",
    "applied": "practical use: guides, case studies, real-world results and lessons",
    "news": "recent developments, announcements and events from the last year",
    "contrarian": "criticism, limitations, failed replications, risks and opposing views",
}
DEEP_ANGLES = {
    "historical": "origins, key milestones and how thinking changed over time",
    "adjacent": "related fields and analogous problems that shed light on it",
    "data": "datasets, statistics, benchmarks and hard numbers",
}
DEEP_PLAN_PROMPT = """You plan web research for a personal knowledge base.

TOPIC: {topic}
{mode_note}
ANGLES:
{angles}

ALREADY IN THIS NOTEBOOK (do not search for these again): {known}

Return JSON only: {{"angles": [{{"angle": "<angle name>", "queries": ["<web search query>", "..."]}}]}}
- {q} queries per angle: short web searches (3-8 words), specific, each different from the others.
- Use exactly the angle names above."""

DEEP_GAP_PROMPT = """You steer round {round} of web research on: {topic}

SOURCES SAVED SO FAR (angle · title — what it covers):
{found}

QUERIES ALREADY RUN: {queries}

What is still missing? Look for open questions, angles with little coverage, and claims backed by only one side.
Return JSON only: {{"gaps": ["<short description>", "..."], "queries": [{{"angle": "<angle>", "query": "<new web search>"}}], "done": false}}
- At most {n} new queries, none repeating an earlier one (3-8 words each).
- "done": true only if the topic is now well covered from every angle."""

THESIS_ANGLES = {
    "supporting": "studies and sources that find evidence FOR the claim",
    "opposing": "studies and sources that find evidence AGAINST the claim, null results, failed replications",
    "mechanistic": "the proposed mechanism: does each causal step hold up?",
    "meta": "systematic reviews, meta-analyses and expert consensus statements",
    "adjacent": "related claims, confounders and alternative explanations",
}
THESIS_PLAN_PROMPT = """You design a test of a claim using web evidence, for a personal knowledge base.

CLAIM: {claim}

First make the claim testable, then plan searches.
ANGLES:
{angles}

Return JSON only:
{{"variables": ["<the cause, the effect, the population, the mechanism…>"],
  "predictions": ["<if the claim is true, we should find…>"],
  "falsification": ["<the claim is in trouble if we find…>"],
  "angles": [{{"angle": "<angle name>", "queries": ["<web search query>", "..."]}}]}}
- 2 queries per angle: short web searches (3-8 words). Opposing queries must look for null or negative results.
- Use exactly the angle names above."""

THESIS_CLASSIFY_PROMPT = """CLAIM: {claim}

SOURCE: {title}
{text}

How does this source bear on the claim? Judge only from the text above.
Return JSON only: {{"stance": "supports|opposes|mixed|irrelevant", "strength": "strong|moderate|weak",
"kind": "meta-analysis|review|trial|observational|animal|in-vitro|expert|news|opinion|other",
"finding": "<one sentence: what this source shows about the claim>"}}
- strong = direct, well-designed evidence about the exact claim; weak = indirect, small, or opinion."""

THESIS_GAP_PROMPT = """You steer round {round} of research testing the claim: {claim}

EVIDENCE SO FAR ({balance}):
{found}

QUERIES ALREADY RUN: {queries}

The {weaker} side has less evidence. Search mainly for it — fight confirmation bias — and for anything the predictions
and falsification criteria below still lack:
PREDICTIONS: {predictions}
FALSIFICATION: {falsification}

Return JSON only: {{"gaps": ["<short description>", "..."], "queries": [{{"angle": "<supporting|opposing|mechanistic|meta|adjacent>", "query": "<new web search>"}}], "done": false}}
- At most {n} new queries, none repeating an earlier one."""

THESIS_VERDICT_PROMPT = """Give a verdict on the claim from the evidence below only.

CLAIM: {claim}
PREDICTIONS: {predictions}
FALSIFICATION: {falsification}

EVIDENCE (stance · strength · kind · finding):
{evidence}

Return JSON only: {{"verdict": "supported|partially supported|contradicted|insufficient evidence|mixed",
"reasoning": "<3-5 sentences weighing the strongest evidence on each side>",
"for": ["<strongest point for>", "..."], "against": ["<strongest point against>", "..."],
"open_questions": ["<what would settle it>", "..."]}}"""

VERDICTS = ("supported", "partially supported", "contradicted", "insufficient evidence", "mixed")
_STRENGTH = {"strong": 3, "moderate": 2, "weak": 1}


def evidence_balance(evidence):
    """Code's own tally of the evidence: counts and strength-weighted scores per stance."""
    rel = [e for e in evidence if e.get("stance") in ("supports", "opposes", "mixed")]
    sc = {s: sum(_STRENGTH.get(e.get("strength"), 1) for e in rel if e["stance"] == s) for s in ("supports", "opposes", "mixed")}
    n = {s: sum(1 for e in rel if e["stance"] == s) for s in ("supports", "opposes", "mixed")}
    return {"relevant": len(rel), "irrelevant": len(evidence) - len(rel), "count": n, "score": sc}


def check_verdict(verdict, bal):
    """Hold the model's verdict to the evidence. Returns (verdict, note) — note explains any change."""
    v = str(verdict or "").strip().lower()
    if v not in VERDICTS:
        v, note = "mixed", f"the model gave no valid verdict ('{verdict}'); code used 'mixed'"
    else:
        note = ""
    s, o = bal["score"]["supports"], bal["score"]["opposes"]
    if bal["relevant"] < 3 and v != "insufficient evidence":
        return "insufficient evidence", f"only {bal['relevant']} relevant source(s) — code requires at least 3 for a verdict (the model said '{v}')"
    if v == "supported" and not (s > 2 * o):
        return ("partially supported" if s > o else "mixed"), f"the model said 'supported', but the weighted evidence is {s} for vs {o} against"
    if v == "partially supported" and not s > o:
        return "mixed", f"the model said 'partially supported', but the weighted evidence is {s} for vs {o} against"
    if v == "contradicted" and not o > s:
        return "mixed", f"the model said 'contradicted', but the weighted evidence is {s} for vs {o} against"
    return v, note


def _classify_evidence(router, vault, claim, s):
    try:
        f = vault.root / s["path"]
        text = read_source(f, vault, log=lambda *a: None) if f.suffix != ".md" else parse_frontmatter(f.read_text("utf8", errors="replace"))[1]
    except (SystemExit, Exception):
        text = s.get("snippet", "")
    try:
        j = router.json("condense", SYS_EDITOR, THESIS_CLASSIFY_PROMPT.format(claim=claim, title=s["title"], text=text[:4000]))
    except Exception as e:
        j = {"stance": "irrelevant", "strength": "weak", "kind": "other", "finding": f"could not classify: {e}"}
    stance = str(j.get("stance") or "").lower().strip()
    strength = str(j.get("strength") or "").lower().strip()
    return {"path": s["path"], "title": s["title"], "url": s["url"], "angle": s.get("angle", ""), "round": s.get("round", 1),
            "stance": stance if stance in ("supports", "opposes", "mixed", "irrelevant") else "mixed",
            "strength": strength if strength in _STRENGTH else "weak",
            "kind": str(j.get("kind") or "other").lower()[:20], "finding": " ".join(str(j.get("finding") or "").split())[:300]}


_SEARCH_SEMS = {}


def _search_sem(cfg, name):
    n = int((cfg.get("search_concurrency") or {}).get(name) or 2)
    return _SEARCH_SEMS.setdefault((name, n), threading.Semaphore(n))


def _on_topic(h, terms):
    if not terms or not h.get("snippet"):
        return True
    text = (h["title"] + " " + h["snippet"]).lower()
    return any(t in text for t in terms)


class DeepResearcher(VaultService):
    """Deep research and thesis mode: parallel rounds of searching, then a verdict page.

    Get one with vault.deep_researcher; the module-level functions below do the same for code written before the package."""

    def write_thesis_page(self, claim, st, verdict, note, v, bal, file_topic=None):
        """The thesis page: verdict, testable claim, evidence for/against with footnotes to the saved sources. One undoable run."""
        vault = self.vault
        title = clean_title("Thesis — " + claim[:90])
        if vault.find(title):
            title = clean_title(f"{title} {stamp().replace(':', '')}")
        ev = [e for e in st["evidence"] if e["stance"] != "irrelevant"]
        fn = {e["path"]: i for i, e in enumerate(ev, 1)}
        order = {"strong": 0, "moderate": 1, "weak": 2}
        def items(stance):
            xs = sorted((e for e in ev if e["stance"] == stance), key=lambda e: order.get(e["strength"], 3))
            return [f"- **{e['strength']}** · {e['kind']} — {e['finding'] or e['title']}[^{fn[e['path']]}]" for e in xs] or ["- none found"]
        tp = st.get("thesis_plan") or {}
        lines = [f"# {title}", "", f"> [!verdict] {verdict.capitalize()}", f"> {v.get('reasoning') or ''}".rstrip()]
        if note:
            lines += [">", f"> *Checked by code: {note}.*"]
        lines += ["", f"**Claim:** {claim}", "",
                  f"**Evidence balance (code's tally):** {bal['count']['supports']} for · {bal['count']['opposes']} against · "
                  f"{bal['count']['mixed']} mixed · weighted {bal['score']['supports']} vs {bal['score']['opposes']} "
                  f"(strong 3, moderate 2, weak 1) · {bal['irrelevant']} off-target source(s) left out", "",
                  "## Making the claim testable", ""]
        for head, key in (("Variables", "variables"), ("If it is true we should find", "predictions"), ("It is in trouble if we find", "falsification")):
            if tp.get(key):
                lines += [f"**{head}:**", ""] + [f"- {x}" for x in tp[key]] + [""]
        lines += ["## Evidence for", ""] + items("supports") + ["", "## Evidence against", ""] + items("opposes") +              ["", "## Mixed evidence", ""] + items("mixed") + [""]
        if v.get("for") or v.get("against"):
            lines += ["## Strongest points", ""] + [f"- For: {x}" for x in v.get("for") or []] + [f"- Against: {x}" for x in v.get("against") or []] + [""]
        if v.get("open_questions"):
            lines += ["## Open questions", ""] + [f"- {x}" for x in v["open_questions"]] + [""]
        lines += ["## How this was researched", "",
                  f"{len(st['rounds'])} round(s), {len(st['queries_done'])} searches, {len(st['evidence'])} sources classified "
                  f"(angles: {', '.join(sorted({e['angle'] for e in st['evidence']}))}). Round 2 and later searched mainly the weaker side. "
                  f"Research run `{st['run']}`. The sources are saved in `raw/web/` and are not yet compiled into wiki pages.", ""]
        lines += [f"[^{i}]: [{e['title']}]({e['url']}) · `{e['path']}`" for e, i in ((e, fn[e["path"]]) for e in ev)]
        run = RunRecord(vault, "thesis", label=title)
        prev, vault.recorder = getattr(vault, "recorder", None), run
        try:
            vault.write_page(title, "analysis", "\n".join(lines), {
                "summary": f"Thesis test: {verdict} — {claim[:120]}", "thesis": claim, "verdict": verdict,
                "evidence": f"{bal['count']['supports']} for, {bal['count']['opposes']} against, {bal['count']['mixed']} mixed",
                "research_run": st["run"], **({"topics": [file_topic]} if file_topic else {})})
        finally:
            vault.recorder = prev
        if file_topic:
            update_topic_hub(vault, file_topic)
        vault.rebuild_index()
        run.save("checked", {"created": [title], "updated": []})
        vault.log("thesis", title, f"- verdict: {verdict}" + (f" (code: {note})" if note else "") + f"\n- run: `{run.id}` · research `{st['run']}`")
        return title, run.id

    def _run_spend(self, since, runs):
        vault = self.vault
        return round(sum(r.get("usd") or 0 for r in Meter(vault).records(since=since) if r.get("run") in runs), 6)

    def deep_research(self, topic, deep=False, rounds=None, min_time=0, max_sources=None, max_usd=None, per_round=None,
                      provider=None, file_topic=None, compile=False, llm=None, log=print, stop=None, resume=None,
                      approve=None, run_id=None, thesis=False):
        """Multi-angle research in rounds. min_time (seconds) keeps going until that much time has passed; otherwise
        `rounds` rounds (default 1). Returns a result like research() plus rounds, angles and (with compile) pages."""
        vault = self.vault
        cfg = vault.config()
        sdir = vault.root / ".wisewiki" / "research"
        sdir.mkdir(parents=True, exist_ok=True)
        if resume:
            f = sdir / f"{resume}.json"
            if not f.exists():
                raise ValueError(f"no research run '{resume}' to resume")
            st = json.loads(f.read_text("utf8"))
            if st.get("status") in ("done", "checked"):
                raise ValueError("that research run already finished")
            topic, rid = st["topic"], st["run"]
            o = st["settings"]
            deep, rounds, min_time, max_sources, max_usd, per_round = o["deep"], o["rounds"], o["min_time"], o["max_sources"], o["max_usd"], o["per_round"]
            provider, file_topic, compile = o["provider"], o["file_topic"], o["compile"]
            thesis = bool(o.get("thesis"))
            log(f"▶ resuming research run {rid} at round {len(st['rounds']) + 1}")
        else:
            topic = " ".join(str(topic or "").split())
            if not topic:
                raise ValueError("what should I research? e.g. /research gut microbiome --deep")
            rid = run_id or ("deep-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex())
            st = None
        name = provider or cfg.get("research_provider") or "searxng"
        min_time = int(min_time or 0)
        rounds = int(rounds or (cfg.get("deep_max_rounds") if min_time else 2 if thesis else 1) or 1)
        per_round = int(per_round or (8 if deep else cfg.get("deep_per_round") or 5))
        max_sources = int(max_sources or cfg.get("deep_max_sources") or 40)
        max_usd = float(cfg.get("deep_max_usd") or 0) if max_usd is None else float(max_usd)
        workers = max(1, int(cfg.get("deep_workers") or 4))
        question = topic.rstrip().endswith("?") and not thesis
        angles = THESIS_ANGLES if thesis else {**RESEARCH_ANGLES, **(DEEP_ANGLES if deep else {})}
        if st is None:
            st = {"run": rid, "kind": "deep", "topic": topic, "status": "running", "started": stamp(), "since": dt.datetime.now().isoformat(timespec="seconds"),
                  "elapsed": 0.0, "settings": {"deep": deep, "rounds": rounds, "min_time": min_time, "max_sources": max_sources, "max_usd": max_usd,
                                              "per_round": per_round, "provider": name, "file_topic": file_topic or "", "compile": compile,
                                              "thesis": thesis},
                  "thesis_plan": {}, "evidence": [],
                  "rounds": [], "saved": [], "have": [], "skipped": [], "failed": [], "queries_done": [], "seen": [], "next": [],
                  "llm_runs": [], "raw_before": _raw_state(vault),
                  "wiki_before": {pg["path"].name: _sha(pg["path"]) for pg in vault.page_meta_all()}}
        sfile = sdir / f"{rid}.json"

        def save_state():
            sfile.write_text(json.dumps(st, ensure_ascii=False, indent=1), "utf8")

        terms = _topic_terms(topic)
        router = Router(vault, override=llm, log=log, op="research", label=f"deep research: {topic[:60]}")
        st["llm_runs"] = list(dict.fromkeys(st["llm_runs"] + [router.run]))
        t_start = time.time() - float(st.get("elapsed") or 0)
        seen = set(st["seen"])
        label = f"research: {topic[:60]}"

        log(f"▶ {'thesis test' if thesis else 'deep research'}: {topic}  ({len(angles) if not question else 'sub-question'} angles · {SEARCH_PROVIDERS.get(name, {}).get('label', name)} · "
            + (f"{min_time // 60} min" if min_time else f"{rounds} round(s)") + f" · up to {max_sources} sources"
            + (f" · cap ${max_usd:g}" if max_usd else "") + ")")
        log(f"  run: {rid}")

        # ── plan the first round
        if not st["rounds"] and not st["next"]:
            known = ", ".join(pg["title"] for pg in vault.page_meta_all()[:80]) or "(nothing yet)"
            mode_note = (f"The topic is a question: split it into {len(angles) - 1} sub-questions and use each short sub-question "
                         "as an angle name instead of the angles below.\n") if question else ""
            try:
                if thesis:
                    plan = router.json("plan", SYS_EDITOR, THESIS_PLAN_PROMPT.format(
                        claim=topic, angles="\n".join(f"- {k}: {v}" for k, v in angles.items())))
                    st["thesis_plan"] = {k: [" ".join(str(x).split())[:200] for x in (plan.get(k) or [])][:6]
                                         for k in ("variables", "predictions", "falsification")}
                    for k in ("predictions", "falsification"):
                        for x in st["thesis_plan"][k][:3]:
                            log(f"    {k[:-1] if k == 'predictions' else 'falsified if'}: {x}")
                else:
                    plan = router.json("plan", SYS_EDITOR, DEEP_PLAN_PROMPT.format(
                        topic=topic, mode_note=mode_note, angles="\n".join(f"- {k}: {v}" for k, v in angles.items()), known=known, q=2))
                tasks = []
                for a in plan.get("angles") or []:
                    ang = str(a.get("angle") or "").strip()[:60]
                    if not ang or (not question and ang.lower() not in angles):
                        continue
                    for q in (a.get("queries") or [])[:3]:
                        q = " ".join(str(q).split())[:160]
                        if q and q.lower() not in {x["query"].lower() for x in tasks}:
                            tasks.append({"angle": ang.lower() if not question else ang, "query": q})
            except Exception as e:
                log(f"  ⚠ planning failed ({e}); searching each angle directly")
                tasks = []
            if not tasks:
                tasks = [{"angle": k, "query": f"{topic} {k if k != 'news' else 'latest news'}"} for k in angles]
            st["next"] = tasks
            save_state()
            if approve is not None and not approve(tasks):
                st["status"] = "cancelled"
                save_state()
                return {"run": rid, "topic": topic, "cancelled": True, "plan": tasks}

        stop_reason = ""
        while True:
            elapsed = time.time() - t_start
            n_round = len(st["rounds"]) + 1
            spent = self._run_spend(st["since"], {rid, *st["llm_runs"]})
            if stop is not None and stop.is_set():
                stop_reason = "stopped by you"
            elif len(st["saved"]) >= max_sources:
                stop_reason = f"reached {max_sources} sources"
            elif max_usd and spent >= max_usd:
                stop_reason = f"cost cap reached (${spent:.3f} of ${max_usd:g})"
            elif search_block(vault, name):
                stop_reason = search_block(vault, name)
            elif n_round > 1 and min_time and elapsed >= min_time:
                stop_reason = f"time budget used ({int(elapsed // 60)} min)"
            elif n_round > rounds and not min_time:
                stop_reason = f"finished {rounds} round(s)"
            elif n_round > int(cfg.get("deep_max_rounds") or 30):
                stop_reason = "round limit reached"
            if stop_reason:
                break
            if not st["next"] and st["rounds"]:            # what's missing? plan this round from what was found
                found = "\n".join(f"- {s.get('angle', '')} · {s['title']} — {s.get('snippet', '')[:160]}" for s in st["saved"][-40:])
                try:
                    if thesis:
                        bal = evidence_balance(st["evidence"])
                        weaker = "opposing" if bal["score"]["supports"] >= bal["score"]["opposes"] else "supporting"
                        found = "\n".join(f"- {e['stance']} · {e['strength']} · {e['finding'] or e['title']}" for e in st["evidence"][-40:])
                        log(f"    weaker side so far: {weaker} ({bal['score']['supports']} for vs {bal['score']['opposes']} against)")
                        g = router.json("plan", SYS_EDITOR, THESIS_GAP_PROMPT.format(
                            round=n_round, claim=topic, found=found or "(none)", queries="; ".join(st["queries_done"][-60:]), n=len(angles),
                            balance=f"{bal['count']['supports']} for, {bal['count']['opposes']} against, {bal['count']['mixed']} mixed",
                            weaker=weaker, predictions="; ".join(st["thesis_plan"].get("predictions") or []) or "(none)",
                            falsification="; ".join(st["thesis_plan"].get("falsification") or []) or "(none)"))
                    else:
                        g = router.json("plan", SYS_EDITOR, DEEP_GAP_PROMPT.format(
                            round=n_round, topic=topic, found=found, queries="; ".join(st["queries_done"][-60:]), n=len(angles)))
                except Exception as e:
                    log(f"  ⚠ gap analysis failed ({e})")
                    g = {}
                done_q = {q.lower() for q in st["queries_done"]}
                nxt = []
                for x in g.get("queries") or []:
                    q = " ".join(str(x.get("query") or "").split())[:160]
                    if q and q.lower() not in done_q and q.lower() not in {y["query"].lower() for y in nxt}:
                        nxt.append({"angle": str(x.get("angle") or "gap").lower()[:60], "query": q})
                st["rounds"][-1]["gaps"] = [str(x)[:200] for x in (g.get("gaps") or [])][:10]
                for gp in st["rounds"][-1]["gaps"][:5]:
                    log(f"    gap: {gp}")
                if g.get("done") and not min_time:
                    stop_reason = "the model judged the topic well covered"
                    break
                st["next"] = nxt[:len(angles)]
                save_state()
            if not st["next"]:
                stop_reason = "no new questions to search"
                break
            tasks = st["next"]
            st["next"] = []
            log(f"  round {n_round}: {len(tasks)} searches across {len({x['angle'] for x in tasks})} angle(s)")

            # ── search in parallel
            from concurrent.futures import ThreadPoolExecutor
            sem = _search_sem(cfg, name)

            def do_search(task):
                with sem:
                    try:
                        return task, web_search(vault, task["query"], n=8, provider=name, run=rid, label=label), ""
                    except SearchLimitError as e:
                        return task, [], "limit: " + str(e)
                    except ValueError as e:
                        return task, [], str(e)
            with ThreadPoolExecutor(max_workers=workers) as ex:
                results = list(ex.map(do_search, tasks))
            errs = [e for _, _, e in results if e]
            if errs and len(errs) == len(results) and not st["saved"]:
                st["status"] = "error"
                save_state()
                raise (SearchLimitError if errs[0].startswith("limit: ") else ValueError)(errs[0].removeprefix("limit: "))
            st["queries_done"] += [t_["query"] for t_ in tasks]

            # ── candidates: round-robin across searches so every angle is represented
            per_angle = {}                                 # angle -> its hits, alternating between that angle's queries
            for task, hits, _ in results:
                per_angle.setdefault(task["angle"], []).append([{**h, "angle": task["angle"], "query": task["query"]} for h in hits])
            lists = []
            for qs in per_angle.values():
                lists.append([h for i in range(max(len(x) for x in qs)) for x in qs if i < len(x) for h in [x[i]]])
            cands = []
            for i in range(max((len(x) for x in lists), default=0)):
                for lst in lists:
                    if i < len(lst):
                        h = lst[i]
                        key = norm_url(h["url"])
                        if not key or key in seen:
                            continue
                        seen.add(key)
                        why = _prefilter_hit(vault, cfg, h) or ("" if _on_topic(h, terms) else "off-topic for this research")
                        if why:
                            st["skipped"].append({**h, "why": why})
                        else:
                            cands.append(h)
            want = min(per_round, max_sources - len(st["saved"]))
            round_saved = []

            def do_fetch(h):
                return h, _save_hit(vault, cfg, h, {"research_query": h["query"], "research_rank": h["rank"], "research_provider": name,
                                                    "research_run": rid, "research_angle": h["angle"], "research_round": n_round,
                                                    "snippet": h["snippet"]}, file_topic)
            with ThreadPoolExecutor(max_workers=workers) as ex:
                while cands and len(round_saved) < want:              # Stop lets the round in progress finish
                    batch, cands = cands[:max(1, want - len(round_saved))], cands[max(1, want - len(round_saved)):]
                    for h, (status, rec) in ex.map(do_fetch, batch):
                        if status == "saved":
                            rec["round"] = n_round
                            round_saved.append(rec)
                            log(f"    ✓ [{h['angle']}] {h['title']}")
                        else:
                            st[status].append(rec)
            st["saved"] += round_saved
            if thesis and round_saved:                     # how does each new source bear on the claim?
                log(f"  classifying {len(round_saved)} source(s) against the claim")
                for s in round_saved:
                    e = _classify_evidence(router, vault, topic, s)
                    st["evidence"].append(e)
                    log(f"    {e['stance']} · {e['strength']}: {e['title'][:70]}")
            st["rounds"].append({"n": n_round, "at": stamp(), "queries": tasks, "saved": len(round_saved),
                                 "searched": sum(len(h) for _, h, _ in results), "errors": errs})
            st["seen"] = sorted(seen)
            st["elapsed"] = time.time() - t_start
            save_state()
            log(f"  round {n_round}: {len(round_saved)} new source(s) · {len(st['saved'])} in total")
            if stop is not None and stop.is_set():
                stop_reason = "stopped by you"
                break
            lim_err = next((e.removeprefix("limit: ") for e in errs if e.startswith("limit: ")), "")
            if lim_err:
                stop_reason = lim_err
                break
            if not round_saved:
                stop_reason = "saturated: the last round found nothing new"
                break


        log(f"  stopping: {stop_reason}")
        # ── checks: what was reported saved is on disk; nothing else changed; no page written
        before = st["raw_before"]
        after = _raw_state(vault)
        new = {k for k in after if k not in before}
        changed = {k for k in before if k in after and before[k] != after[k]}
        reported = {s["path"] for s in st["saved"]}
        wiki_after = {pg["path"].name: _sha(pg["path"]) for pg in vault.page_meta_all()}
        checks = [
            {"check": "every reported source is on disk", "ok": reported <= set(after) and all(after[k][0] > 0 for k in reported if k in after),
             "level": "error", "detail": ", ".join(sorted(reported - set(after))) or f"{len(reported)} source(s)"},
            {"check": "nothing unreported appeared in raw/", "ok": not (new - reported), "level": "warn",
             "detail": ", ".join(sorted(new - reported)[:5]) or "only the saved sources"},
            {"check": "no existing raw file changed", "ok": not changed, "level": "error", "detail": ", ".join(sorted(changed)[:5])},
            {"check": "wiki pages untouched by research", "ok": wiki_after == st["wiki_before"], "level": "warn",
             "detail": "" if wiki_after == st["wiki_before"] else "pages changed while research ran (another job?)"},
            {"check": "something new was saved", "ok": bool(st["saved"]), "level": "error",
             "detail": f"{len(st['saved'])} new, {len(st['have'])} already saved, {len(st['skipped'])} skipped, {len(st['failed'])} failed"},
        ]
        st["checks"] = checks
        st["stop_reason"] = stop_reason
        st["elapsed"] = time.time() - t_start
        st["status"] = "checked"
        spent = self._run_spend(st["since"], {rid, *st["llm_runs"]})
        st["usd"] = spent
        save_state()
        by_angle = {}
        for s in st["saved"]:
            by_angle[s.get("angle", "")] = by_angle.get(s.get("angle", ""), 0) + 1
        vault.log("research", f"deep: {topic}", f"- run: `{rid}` · {len(st['rounds'])} round(s) · {len(st['saved'])} new source(s) · stop: {stop_reason}\n"
                  + "".join(f"  - `{s['path']}` [{s.get('angle', '')}] — {s['url']}\n" for s in st["saved"]))

        res = {"run": rid, "deep": True, "query": topic, "topic": file_topic or "", "provider": name, "ok": all(c["ok"] for c in checks if c["level"] == "error"),
               "saved": st["saved"], "have": st["have"], "skipped": st["skipped"], "failed": st["failed"], "checks": checks,
               "rounds": [{k: r.get(k) for k in ("n", "saved", "searched", "gaps")} | {"queries": len(r["queries"])} for r in st["rounds"]],
               "angles": by_angle, "stop_reason": stop_reason, "elapsed": int(st["elapsed"]), "searches": len(st["queries_done"]),
               "search_warn": search_warnings(vault, name, cfg),
               "usage": f"{len(st['queries_done'])} searches · {len(st['rounds'])} round(s)" + (f" · ${spent:.3f}" if spent else " · free")}

        # ── thesis: verdict from the model, held to code's own tally of the evidence; then the thesis page
        if thesis:
            bal = evidence_balance(st["evidence"])
            ev_text = "\n".join(f"- {e['stance']} · {e['strength']} · {e['kind']} · {e['finding'] or e['title']}"
                                for e in st["evidence"] if e["stance"] != "irrelevant") or "(no relevant evidence)"
            try:
                v = router.json("answer", SYS_EDITOR, THESIS_VERDICT_PROMPT.format(
                    claim=topic, evidence=ev_text, predictions="; ".join(st["thesis_plan"].get("predictions") or []) or "(none)",
                    falsification="; ".join(st["thesis_plan"].get("falsification") or []) or "(none)"))
            except Exception as e:
                log(f"  ⚠ verdict call failed ({e})")
                v = {}
            verdict, note = check_verdict(v.get("verdict"), bal)
            log(f"  verdict: {verdict}" + (f"  (code: {note})" if note else ""))
            with WRITE_LOCK:
                page, prun = self.write_thesis_page(topic, st, verdict, note, v, bal, file_topic)
            st["verdict"] = {"verdict": verdict, "model_verdict": str(v.get("verdict") or ""), "note": note, "page": page, "page_run": prun}
            res.update({"thesis": True, "verdict": verdict, "model_verdict": str(v.get("verdict") or ""), "verdict_note": note,
                        "reasoning": v.get("reasoning") or "", "balance": bal, "evidence": st["evidence"], "plan": st["thesis_plan"],
                        "page": page, "page_run": prun, "for": v.get("for") or [], "against": v.get("against") or [],
                        "open_questions": v.get("open_questions") or []})
            save_state()

        # ── optional compile: each source a separate checked, undoable ingest; then a synthesis page
        if compile and st["saved"]:
            log(f"▶ compiling {len(st['saved'])} source(s) into the wiki")
            compiled = []
            for s in st["saved"]:
                if stop is not None and stop.is_set():
                    log("  stopped before compiling the rest"); break
                try:
                    with WRITE_LOCK:
                        r = ingest(vault, vault.root / s["path"], log=log, topic=file_topic or None, llm=llm)
                    compiled.append({"path": s["path"], "source": r.get("source"), "created": r.get("created") or [],
                                     "updated": r.get("updated") or [], "run": r.get("run")})
                except (SystemExit, Exception) as e:
                    compiled.append({"path": s["path"], "error": str(e)})
                    log(f"  ✗ {s['path']}: {e}")
            res["compiled"] = compiled
            if any(c.get("source") for c in compiled):
                try:
                    with WRITE_LOCK:
                        q = query(vault, f"What do we now know about {topic}? Give a structured overview: the key findings, how the "
                                         "angles agree or disagree, and the open questions.", save=True, log=log, topic=file_topic or None, llm=llm)
                    res["synthesis"] = q.get("saved")
                except Exception as e:
                    log(f"  ⚠ synthesis page failed: {e}")
            st["compiled"] = compiled
            st["synthesis"] = res.get("synthesis")
            st["status"] = "done"
            save_state()
        else:
            st["status"] = "done"
            save_state()
        log(f"✓ {'thesis test: ' + res['verdict'] + ' · ' if thesis else 'deep research: '}{len(st['saved'])} new source(s) in "
            f"{len(st['rounds'])} round(s) · {res['usage']}" + ("" if compile or thesis else " — nothing added to the wiki yet"))
        _post_hook(vault, "post-research", res, log)
        return res


# ── function API: each call builds the service and runs the method ──

def write_thesis_page(vault, *args, **kwargs):
    """The thesis page: verdict, testable claim, evidence for/against with footnotes to the saved sources. One undoable run. (Same as DeepResearcher(vault).write_thesis_page.)"""
    return DeepResearcher(vault).write_thesis_page(*args, **kwargs)


def _run_spend(vault, *args, **kwargs):
    """See DeepResearcher._run_spend. (Same as DeepResearcher(vault)._run_spend.)"""
    return DeepResearcher(vault)._run_spend(*args, **kwargs)


def deep_research(vault, *args, **kwargs):
    """Multi-angle research in rounds. min_time (seconds) keeps going until that much time has passed; otherwise (Same as DeepResearcher(vault).deep_research.)"""
    return DeepResearcher(vault).deep_research(*args, **kwargs)
