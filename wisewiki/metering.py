"""wisewiki.metering: Usage metering, budgets, search limits and page usage."""

import datetime as dt
import json
import threading

from .config import SEARCH_PROVIDERS
from .util import stamp
from .llm import PRICES
from .util import VaultService


# ───────────────────────────── usage metering ─────────────────────────────
# Every LLM call appends one JSON line to vault/.wisewiki/usage.jsonl (hidden: never served or committed).
# Tokens come from the provider's own response; cost = tokens × price table, or the exact figure when the
# API reports one (xAI). Local calls are metered too (cost 0) so you can see the local/cloud mix.

METER_LOCK = threading.Lock()


def price_for(cfg, prov, model):
    """(input, output) USD per 1M tokens, or None if unknown."""
    table = {**PRICES, **(cfg.get("prices") or {})}
    best = None
    for key in table:
        if model == key or model.startswith(key):
            if best is None or len(key) > len(best):
                best = key
    if best:
        return list(table[best])
    return list(prov["price"]) if prov.get("price") else None


def cost_of(usage, price):
    """USD for one call. Cache reads ≈ 10% and cache writes ≈ 125% of the input price (provider list prices)."""
    if usage.get("usd") is not None:
        return usage["usd"], True
    if not price:
        return None, False
    pin, pout = price
    usd = (usage["in"] * pin + usage["cache_read"] * pin * 0.1 + usage["cache_write"] * pin * 1.25
           + usage["out"] * pout) / 1e6
    return usd, False


class Meter:
    def __init__(self, vault):
        self.vault = vault
        self.path = vault.shared / "usage.jsonl"
        self.notebook = vault.notebook

    def record(self, **rec):
        rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"), **({"notebook": self.notebook} if self.notebook else {}), **rec}
        with METER_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def records(self, since=None, until=None):
        if not self.path.exists():
            return []
        out = []
        with self.path.open(encoding="utf8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if since and r["ts"] < since:
                    continue
                if until and r["ts"] >= until:
                    continue
                out.append(r)
        return out

    def spent(self, since):
        return sum(r.get("usd") or 0 for r in self.records(since=since) if r.get("cloud"))


def period_start(period, now=None):
    now = now or dt.datetime.now()
    if period == "day":
        return now.strftime("%Y-%m-%dT00:00:00")
    if period == "week":
        return (now - dt.timedelta(days=now.weekday())).strftime("%Y-%m-%dT00:00:00")
    if period == "month":
        return now.strftime("%Y-%m-01T00:00:00")
    if period == "30d":
        return (now - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
    return None  # all


# ───────────────────────────── search limits ─────────────────────────────
# Paid web search (Brave, Tavily) is metered like a model call and also has its own limits per provider, because
# their plans count searches: budget.search = {"brave": {"daily_searches": 0, "monthly_searches": 2000,
# "daily_usd": 0, "monthly_usd": 5}}. 0 or missing = no limit. Checked before every request; a reservation counter
# keeps parallel searches (deep research) from overshooting a limit.

SEARCH_LIMIT_KEYS = ("daily_searches", "monthly_searches", "daily_usd", "monthly_usd")
SEARCH_LOCK = threading.Lock()
SEARCH_PENDING = {}                     # provider -> searches reserved but not yet recorded (this process)


class SearchLimitError(ValueError):
    """A search was refused because a budget or a search limit is reached."""


def _clean_search_limits(v):
    out = {}
    for name, lim in (v or {}).items():
        if name not in ("brave", "tavily", "searxng"):
            raise ValueError(f"unknown search provider {name!r}")
        clean = {k: max(0.0, float(x)) for k, x in (lim or {}).items() if k in SEARCH_LIMIT_KEYS and x not in (None, "")}
        clean = {k: (int(x) if k.endswith("searches") else x) for k, x in clean.items() if x}
        if clean:
            out[name] = clean
    return out


def _limit_text(name, row):
    per = "today" if row["period"] == "day" else "this month"
    if row["unit"] == "searches":
        return f"{SEARCH_PROVIDERS[name]['label']}: {int(row['used']):,} of {int(row['limit']):,} searches {per}"
    return f"{SEARCH_PROVIDERS[name]['label']}: ${row['used']:.3f} of ${row['limit']:g} {per}"


# ───────────────────────────── usage & eval ─────────────────────────────
# Which pages answers actually read and cite (.wisewiki/page-usage.jsonl), and a small test set of questions with the
# pages they should find (.wisewiki/eval.jsonl) — so retrieval settings are compared by numbers, not by feel.


class Usage(VaultService):
    """Tokens, cost, budgets, search limits and page usage for this vault's library.

    Get one with vault.usage; the module-level functions below do the same for code written before the package."""

    def budget_status(self, cfg=None):
        vault = self.vault
        cfg = cfg or vault.config()
        b = cfg.get("budget") or {}
        m = Meter(vault)
        out = {}
        for key, period in (("daily_usd", "day"), ("monthly_usd", "month")):
            limit = float(b.get(key) or 0)
            spent = m.spent(period_start(period))
            out[period] = {"limit": limit, "spent": round(spent, 6),
                           "pct": (spent / limit) if limit else None, "over": bool(limit) and spent >= limit}
        out["warn_at"] = float(b.get("warn_at") or 0.8)
        return out

    def search_usage(self, cfg=None):
        """Per search provider: searches and dollars today and this month, its limits, and how close each one is."""
        vault = self.vault
        cfg = cfg or vault.config()
        b = cfg.get("budget") or {}
        limits = b.get("search") or {}
        warn_at = float(b.get("warn_at") or 0.8)
        prices = cfg.get("search_prices") or {}
        day0, month0 = period_start("day"), period_start("month")
        used = {}
        for r in Meter(vault).records(since=month0):
            if r.get("task") != "search" or not r.get("ok", True):
                continue
            u = used.setdefault(r.get("provider"), {"day": [0, 0.0], "month": [0, 0.0]})
            n, usd = int(r.get("searches") or 1), float(r.get("usd") or 0)
            u["month"][0] += n; u["month"][1] += usd
            if r["ts"] >= day0:
                u["day"][0] += n; u["day"][1] += usd
        out = {}
        for name in SEARCH_PROVIDERS:
            lim = limits.get(name) or {}
            u = used.get(name) or {"day": [0, 0.0], "month": [0, 0.0]}
            if not lim and not u["month"][0] and name == "searxng":
                continue
            rows = []
            for per, key_n, key_u in (("day", "daily_searches", "daily_usd"), ("month", "monthly_searches", "monthly_usd")):
                for key, val, unit in ((key_n, u[per][0], "searches"), (key_u, u[per][1], "usd")):
                    if lim.get(key):
                        pct = val / lim[key]
                        rows.append({"key": key, "period": per, "unit": unit, "used": round(val, 6), "limit": lim[key],
                                     "pct": round(pct, 4), "over": pct >= 1, "warn": warn_at <= pct < 1})
            out[name] = {"label": SEARCH_PROVIDERS[name]["label"], "price": float(prices.get(name, 0) or 0),
                         "today": {"searches": u["day"][0], "usd": round(u["day"][1], 6)},
                         "month": {"searches": u["month"][0], "usd": round(u["month"][1], 6)},
                         "limits": lim, "checks": rows,
                         "over": any(r_["over"] for r_ in rows), "warn": any(r_["warn"] for r_ in rows)}
        return out

    def search_block(self, name, cfg=None, extra=0):
        """Why the next search with this provider must not run ('' = it may). extra = searches already reserved."""
        vault = self.vault
        cfg = cfg or vault.config()
        price = float((cfg.get("search_prices") or {}).get(name, 0) or 0)
        if price:
            bs = self.budget_status(cfg)
            if bs["day"]["over"]:
                return "the daily budget is used up — paid search is paused until tomorrow (SearXNG still works)"
            if bs["month"]["over"]:
                return "the monthly budget is used up — paid search is paused (SearXNG still works)"
        st = self.search_usage(cfg).get(name) or {}
        for row in st.get("checks") or []:
            nxt = row["used"] + (1 + extra if row["unit"] == "searches" else price * (1 + extra))
            if nxt > row["limit"] + 1e-9:
                when = "tomorrow" if row["period"] == "day" else "next month"
                return f"search limit reached — {_limit_text(name, row)}; it resets {when}. Raise it in 📊 Usage or with wisewiki.py budget --search {name}"
        return ""

    def search_warnings(self, name, cfg=None):
        """Plain-language warnings for limits of this provider at or past the warning share."""
        vault = self.vault
        st = self.search_usage(cfg).get(name) or {}
        return [_limit_text(name, r) + (" — reached" if r["over"] else f" ({r['pct']:.0%})") for r in st.get("checks") or [] if r["over"] or r["warn"]]

    def usage_summary(self, period="month"):
        """Totals and breakdowns for a period: by provider/model, task, operation, day, and per run."""
        vault = self.vault
        recs = Meter(vault).records(since=period_start(period))
        def blank():
            return {"calls": 0, "in": 0, "out": 0, "usd": 0.0, "unpriced": 0}
        total, by_model, by_task, by_op, by_day, runs = blank(), {}, {}, {}, {}, {}
        for r in recs:
            tin = (r.get("in") or 0) + (r.get("cache_read") or 0) + (r.get("cache_write") or 0)
            key_model = f"{r.get('provider')} · {r.get('model')}"
            day = r["ts"][:10]
            for bucket, k in ((by_model, key_model), (by_task, r.get("task") or "?"), (by_op, r.get("op") or "?"), (by_day, day), (None, None)):
                b = total if bucket is None else bucket.setdefault(k, blank())
                b["calls"] += 1
                b["in"] += tin
                b["out"] += r.get("out") or 0
                b["usd"] += r.get("usd") or 0
                b["unpriced"] += 1 if (r.get("cloud") and r.get("usd") is None) else 0
            by_model[key_model]["cloud"] = bool(r.get("cloud"))
            run = runs.setdefault(r.get("run") or r["ts"], {"run": r.get("run"), "ts": r["ts"], "op": r.get("op"),
                                                          "label": r.get("label", ""), "calls": 0, "in": 0, "out": 0,
                                                          "usd": 0.0, "providers": set()})
            run["calls"] += 1
            run["in"] += tin
            run["out"] += r.get("out") or 0
            run["usd"] += r.get("usd") or 0
            run["providers"].add(r.get("provider"))
            day_prov = by_day[day].setdefault("by_provider", {})
            day_prov[r.get("provider")] = day_prov.get(r.get("provider"), 0) + (r.get("usd") or 0)
        run_list = sorted(runs.values(), key=lambda x: x["ts"], reverse=True)
        for x in run_list:
            x["providers"] = sorted(p for p in x["providers"] if p)
        cloud_in = sum(v["in"] + v["out"] for k, v in by_model.items() if v.get("cloud"))
        all_tok = total["in"] + total["out"]
        return {"period": period, "since": period_start(period), "total": total, "by_model": by_model, "by_task": by_task,
                "by_op": by_op, "by_day": dict(sorted(by_day.items())), "runs": run_list[:50],
                "cloud_share": (cloud_in / all_tok) if all_tok else 0, "budget": self.budget_status(),
                "search": self.search_usage()}

    def usage_csv(self, period="all"):
        vault = self.vault
        import csv
        import io
        cols = ["ts", "run", "op", "label", "task", "provider", "model", "cloud", "in", "out", "cache_read",
                "cache_write", "reasoning", "usd", "exact", "ms", "ok", "error"]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in Meter(vault).records(since=period_start(period)):
            w.writerow(r)
        return buf.getvalue()

    def record_page_usage(self, question, read, cited):
        vault = self.vault
        f = vault.root / ".wisewiki" / "page-usage.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a", encoding="utf8") as fh:
            fh.write(json.dumps({"at": stamp(), "q": question[:300], "read": list(read), "cited": list(cited)}, ensure_ascii=False) + "\n")

    def page_usage(self):
        """{title: {"read": n, "cited": n, "last": stamp}} plus {"_answers": total}."""
        vault = self.vault
        f = vault.root / ".wisewiki" / "page-usage.jsonl"
        out, total = {}, 0
        if f.exists():
            for line in f.read_text("utf8").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                total += 1
                for k in ("read", "cited"):
                    for x in r.get(k) or []:
                        e = out.setdefault(x, {"read": 0, "cited": 0, "last": ""})
                        e[k] += 1
                        e["last"] = max(e["last"], r.get("at") or "")
        out["_answers"] = total
        return out


# ── function API: each call builds the service and runs the method ──

def budget_status(vault, *args, **kwargs):
    """See Usage.budget_status. (Same as Usage(vault).budget_status.)"""
    return Usage(vault).budget_status(*args, **kwargs)


def search_usage(vault, *args, **kwargs):
    """Per search provider: searches and dollars today and this month, its limits, and how close each one is. (Same as Usage(vault).search_usage.)"""
    return Usage(vault).search_usage(*args, **kwargs)


def search_block(vault, *args, **kwargs):
    """Why the next search with this provider must not run ('' = it may). extra = searches already reserved. (Same as Usage(vault).search_block.)"""
    return Usage(vault).search_block(*args, **kwargs)


def search_warnings(vault, *args, **kwargs):
    """Plain-language warnings for limits of this provider at or past the warning share. (Same as Usage(vault).search_warnings.)"""
    return Usage(vault).search_warnings(*args, **kwargs)


def usage_summary(vault, *args, **kwargs):
    """Totals and breakdowns for a period: by provider/model, task, operation, day, and per run. (Same as Usage(vault).usage_summary.)"""
    return Usage(vault).usage_summary(*args, **kwargs)


def usage_csv(vault, *args, **kwargs):
    """See Usage.usage_csv. (Same as Usage(vault).usage_csv.)"""
    return Usage(vault).usage_csv(*args, **kwargs)


def record_page_usage(vault, *args, **kwargs):
    """See Usage.record_page_usage. (Same as Usage(vault).record_page_usage.)"""
    return Usage(vault).record_page_usage(*args, **kwargs)


def page_usage(vault, *args, **kwargs):
    """{title: {"read": n, "cited": n, "last": stamp}} plus {"_answers": total}. (Same as Usage(vault).page_usage.)"""
    return Usage(vault).page_usage(*args, **kwargs)
