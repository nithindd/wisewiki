"""wisewiki.evaluation: Retrieval evaluation sets and runs."""

import datetime as dt
import json

from .util import clean_title, stamp
from .llm import LLMError
from .search import SearchIndex, keyword_hits
from .answering import query
from .util import VaultService


class Evaluator(VaultService):
    """A small set of test questions with expected pages, and runs that score retrieval.

    Get one with vault.evaluator; the module-level functions below do the same for code written before the package."""

    def _eval_file(self):
        vault = self.vault
        return vault.root / ".wisewiki" / "eval.jsonl"

    def eval_set(self):
        vault = self.vault
        f = self._eval_file()
        out = []
        if f.exists():
            for line in f.read_text("utf8").splitlines():
                try:
                    r = json.loads(line)
                    if r.get("q") and r.get("expect"):
                        out.append(r)
                except ValueError:
                    continue
        return out

    def eval_add(self, question, expect, note=""):
        """Add a test question with the pages a good answer must find. Pages must exist."""
        vault = self.vault
        question = " ".join(str(question or "").split())
        expect = [x.strip() for x in (expect.split(",") if isinstance(expect, str) else expect or []) if str(x).strip()]
        if not question or not expect:
            raise ValueError("a test question needs the question and at least one expected page")
        titles = []
        for e in expect:
            p = vault.find(clean_title(e))
            if not p:
                raise ValueError(f"no page “{e}”")
            titles.append(p.stem)
        rows = [r for r in self.eval_set() if r["q"].lower() != question.lower()]
        rows.append({"q": question, "expect": titles, "added": stamp(), **({"note": note} if note else {})})
        f = self._eval_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf8")
        return {"q": question, "expect": titles, "total": len(rows)}

    def eval_remove(self, question):
        vault = self.vault
        rows = [r for r in self.eval_set() if r["q"].lower() != str(question).strip().lower()]
        self._eval_file().write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf8")
        return len(rows)

    def run_eval(self, k=None, answer=False, log=print, llm=None, profile=None):
        """Score retrieval on the test set: hit@k, recall@k and MRR of the expected pages in the search ranking (free, no
        model); with answer=True also run each question and score how many expected pages were read and whether every
        cited page was actually read. Saved under .wisewiki/eval-runs/ and compared with the previous run."""
        vault = self.vault
        cfg = vault.config()
        rows = self.eval_set()
        if not rows:
            raise ValueError("no test questions yet — add some with: wisewiki.py eval add \"question\" --expect \"Page A, Page B\"")
        k = int(k or cfg.get("max_query_pages") or 8)
        log(f"▶ eval: {len(rows)} question(s), top {k}" + (" + full answers" if answer else " (retrieval only, no model)"))
        per = []
        for r in rows:
            exp = [e for e in r["expect"]]
            ranked = keyword_hits(vault, r["q"], n=k)
            pos = [ranked.index(e) + 1 for e in exp if e in ranked]
            item = {"q": r["q"], "expect": exp, "top": ranked, "found": [e for e in exp if e in ranked],
                    "hit": bool(pos), "recall": round(len(pos) / len(exp), 3), "rr": round(1 / min(pos), 3) if pos else 0.0}
            if answer:
                try:
                    a = query(vault, r["q"], log=lambda *x: None, llm=llm, profile=profile, record=False)
                    item.update({"read": a["pages"], "cited": a["cited"], "cited_unread": a["cited_unread"],
                                 "read_recall": round(sum(1 for e in exp if e in a["pages"]) / len(exp), 3),
                                 "cited_ok": round(1 - len(a["cited_unread"]) / len(a["cited"]), 3) if a["cited"] else 1.0})
                except (LLMError, SystemExit, ValueError) as e:
                    item["error"] = str(e)
            per.append(item)
            log(f"  {'✓' if item['hit'] else '✗'} {r['q'][:70]} — {len(item['found'])}/{len(exp)} expected in top {k}"
                + (f", read {int(item['read_recall'] * 100)}%" if "read_recall" in item else ""))
        n = len(per)
        m = {"hit": round(sum(x["hit"] for x in per) / n, 3), "recall": round(sum(x["recall"] for x in per) / n, 3),
             "mrr": round(sum(x["rr"] for x in per) / n, 3)}
        if answer:
            ok = [x for x in per if "read_recall" in x]
            if ok:
                m["read_recall"] = round(sum(x["read_recall"] for x in ok) / len(ok), 3)
                m["cited_ok"] = round(sum(x["cited_ok"] for x in ok) / len(ok), 3)
        settings = {"k": k, "graph_expand": str(cfg.get("graph_expand", True)).lower() not in ("false", "0", "off", "none"), "graph_weight": cfg.get("graph_weight", 0.6),
                    "embed_model": cfg.get("embed_model") or "", "search_index": bool(cfg.get("search_index", True) and SearchIndex.available()),
                    "answer": answer, "profile": profile or cfg.get("profile") or ""}
        d = vault.root / ".wisewiki" / "eval-runs"
        d.mkdir(parents=True, exist_ok=True)
        prev = None
        for f in sorted(d.glob("*.json"), reverse=True):
            try:
                prev = json.loads(f.read_text("utf8"))
                break
            except ValueError:
                continue
        delta, changed = {}, []
        if prev:
            delta = {x: round(m[x] - prev["metrics"][x], 3) for x in m if x in prev.get("metrics", {})}
            old = {x["q"]: x for x in prev.get("questions") or []}
            for x in per:
                o = old.get(x["q"])
                if o and o.get("hit") != x["hit"]:
                    changed.append({"q": x["q"], "now": "found" if x["hit"] else "missed"})
        rid = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        res = {"id": rid, "at": stamp(), "metrics": m, "settings": settings, "questions": per,
               "previous": {"id": prev["id"], "metrics": prev["metrics"], "settings": prev["settings"]} if prev else None,
               "delta": delta, "changed": changed}
        (d / f"{rid}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf8")
        log(f"✓ eval: found an expected page for {int(m['hit'] * 100)}% of questions · recall {int(m['recall'] * 100)}% · MRR {m['mrr']}"
            + (f" · read {int(m['read_recall'] * 100)}% · citations read {int(m['cited_ok'] * 100)}%" if "read_recall" in m else "")
            + ("  (vs last: " + ", ".join(f"{x} {'+' if v >= 0 else ''}{round(v * 100)}%" for x, v in delta.items() if x != "mrr") + ")" if delta else ""))
        return res


# ── function API: each call builds the service and runs the method ──

def _eval_file(vault, *args, **kwargs):
    """See Evaluator._eval_file. (Same as Evaluator(vault)._eval_file.)"""
    return Evaluator(vault)._eval_file(*args, **kwargs)


def eval_set(vault, *args, **kwargs):
    """See Evaluator.eval_set. (Same as Evaluator(vault).eval_set.)"""
    return Evaluator(vault).eval_set(*args, **kwargs)


def eval_add(vault, *args, **kwargs):
    """Add a test question with the pages a good answer must find. Pages must exist. (Same as Evaluator(vault).eval_add.)"""
    return Evaluator(vault).eval_add(*args, **kwargs)


def eval_remove(vault, *args, **kwargs):
    """See Evaluator.eval_remove. (Same as Evaluator(vault).eval_remove.)"""
    return Evaluator(vault).eval_remove(*args, **kwargs)


def run_eval(vault, *args, **kwargs):
    """Score retrieval on the test set: hit@k, recall@k and MRR of the expected pages in the search ranking (free, no (Same as Evaluator(vault).run_eval.)"""
    return Evaluator(vault).run_eval(*args, **kwargs)
