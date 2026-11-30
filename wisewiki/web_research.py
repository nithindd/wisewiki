"""wisewiki.web_research: Web research: search providers and saving results."""

import datetime as dt
import json
import os
import re
import time
import urllib.error
import urllib.request
from html import unescape
from urllib.parse import urlencode

from .config import SEARCH_PROVIDERS
from .util import _sha, stamp
from .metering import Meter, SEARCH_LOCK, SEARCH_PENDING, SearchLimitError, search_block, search_warnings
from .hooks import _post_hook
from .web import _prefilter_hit, _raw_state, _save_hit
from .util import VaultService


class Researcher(VaultService):
    """Web research: search providers, filtering and saving results to raw/.

    Get one with vault.researcher; the module-level functions below do the same for code written before the package."""

    def search_status(self):
        """What the viewer shows about research: provider, whether it is ready, and why not."""
        vault = self.vault
        cfg = vault.config()
        name = cfg.get("research_provider") or "searxng"
        sp = SEARCH_PROVIDERS.get(name)
        if not sp:
            return {"provider": name, "ready": False, "reason": f"unknown research provider '{name}'"}
        if sp["key_env"] and not (os.environ.get(sp["key_env"]) or vault.secrets().get(sp["key_env"])):
            return {"provider": name, "label": sp["label"], "ready": False, "key_env": sp["key_env"],
                    "reason": f"{sp['label']} needs an API key ({sp['key_env']})"}
        return {"provider": name, "label": sp["label"], "ready": True, "key_env": sp["key_env"],
                "url": cfg.get("searxng_url") if name == "searxng" else "", "price": float((cfg.get("search_prices") or {}).get(name, 0) or 0)}

    def web_search(self, query, n=10, provider=None, run=None, label=None):
        """One search request. Returns [{rank, title, url, snippet}]. Every request is metered."""
        vault = self.vault
        cfg = vault.config()
        name = provider or cfg.get("research_provider") or "searxng"
        sp = SEARCH_PROVIDERS.get(name)
        if not sp:
            raise ValueError(f"unknown research provider '{name}' (use one of: {', '.join(SEARCH_PROVIDERS)})")
        key = (os.environ.get(sp["key_env"]) or vault.secrets().get(sp["key_env"], "")) if sp["key_env"] else ""
        if sp["key_env"] and not key:
            raise ValueError(f"{sp['label']} needs an API key: python3 wisewiki.py key {name}   (stored as {sp['key_env']})")
        price = float((cfg.get("search_prices") or {}).get(name, 0) or 0)
        with SEARCH_LOCK:                   # check and reserve together, so parallel searches can't overshoot a limit
            why = search_block(vault, name, cfg, extra=SEARCH_PENDING.get(name, 0))
            if why:
                raise SearchLimitError(why)
            SEARCH_PENDING[name] = SEARCH_PENDING.get(name, 0) + 1
        try:
            return self._web_search(cfg, name, sp, key, price, query, n, run, label)
        finally:
            with SEARCH_LOCK:
                SEARCH_PENDING[name] = max(0, SEARCH_PENDING.get(name, 1) - 1)

    def _web_search(self, cfg, name, sp, key, price, query, n, run, label):
        vault = self.vault
        n = max(1, min(int(n), 20))
        hdrs = {"Accept": "application/json", "User-Agent": "wisewiki/1.0 (personal knowledge base)"}
        if name == "searxng":
            base = str(cfg.get("searxng_url") or "http://127.0.0.1:8888").rstrip("/")
            req = urllib.request.Request(f"{base}/search?" + urlencode({"q": query, "format": "json"}), headers=hdrs)
        elif name == "brave":
            url = cfg.get("brave_url") or sp["url"]
            req = urllib.request.Request(f"{url}?" + urlencode({"q": query, "count": n}), headers={**hdrs, "X-Subscription-Token": key})
        else:
            url = cfg.get("tavily_url") or sp["url"]
            req = urllib.request.Request(url, data=json.dumps({"query": query, "max_results": n, "search_depth": "basic"}).encode(),
                                         headers={**hdrs, "Content-Type": "application/json", "Authorization": f"Bearer {key}"}, method="POST")
        t0 = time.time()
        ok, err = True, ""
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf8", errors="replace"))
        except urllib.error.HTTPError as e:
            ok, err = False, f"HTTP {e.code}"
            if name == "searxng" and e.code == 403:
                err += " — enable JSON output in SearXNG's settings.yml (search: formats: [html, json])"
            elif e.code in (401, 403):
                err += f" — check the {sp['key_env']} key"
        except Exception as e:
            ok, err = False, str(getattr(e, "reason", e))
            if name == "searxng":
                err += f" — is SearXNG running at {cfg.get('searxng_url')}? (or switch research_provider to brave or tavily)"
        finally:
            Meter(vault).record(run=run or f"research-{int(t0)}", op="research", label=label or query[:80], task="search", provider=name,
                                model="web-search", cloud=name != "searxng", **{"in": 0, "out": 0}, usd=price if ok else 0.0,
                                exact=True, ms=int((time.time() - t0) * 1000), ok=ok, searches=1)
        if not ok:
            raise ValueError(f"{sp['label']} search failed: {err}")
        if name == "brave":
            items = [(x.get("title"), x.get("url"), x.get("description")) for x in ((data.get("web") or {}).get("results") or [])]
        else:
            items = [(x.get("title"), x.get("url"), x.get("content")) for x in (data.get("results") or [])]
        out = []
        for title, url, snip in items:
            if url and str(url).startswith(("http://", "https://")):
                out.append({"rank": len(out) + 1, "title": re.sub(r"<[^>]+>", "", unescape(title or url)).strip(),
                            "url": url, "snippet": re.sub(r"<[^>]+>", "", unescape(snip or "")).strip()[:300]})
            if len(out) >= n:
                break
        return out

    def research(self, query, n=None, topic=None, provider=None, log=print):
        """Search the web and save the best results into raw/web/ with provenance. Never writes wiki pages.
        Code checks the result with a before/after snapshot of raw/: what was reported saved must really be there."""
        vault = self.vault
        cfg = vault.config()
        query = " ".join(str(query or "").split())
        if not query:
            raise ValueError("what should I research? e.g. /research graph-aware RAG")
        n = max(1, min(int(n or cfg.get("research_results") or 5), 20))
        name = provider or cfg.get("research_provider") or "searxng"
        rid = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex()
        log(f"▶ research: {query}  ({SEARCH_PROVIDERS.get(name, {}).get('label', name)}, up to {n} sources)")
        before = _raw_state(vault)
        wiki_before = {pg["path"].name: _sha(pg["path"]) for pg in vault.page_meta_all()}
        hits = self.web_search(query, n=min(20, n * 2 + 2), provider=name, run=rid, label=f"research: {query[:60]}")
        log(f"  {len(hits)} result(s)")
        saved, have, skipped, failed = [], [], [], []
        buckets = {"saved": saved, "have": have, "skipped": skipped, "failed": failed}
        for h in hits:
            if len(saved) >= n:
                break
            why = _prefilter_hit(vault, cfg, h)
            if why:
                skipped.append({**h, "why": why}); continue
            status, rec = _save_hit(vault, cfg, h, {"research_query": query, "research_rank": h["rank"], "research_provider": name,
                                                    "research_run": rid, "snippet": h["snippet"]}, topic)
            buckets[status].append(rec)
            log({"saved": f"  ✓ saved {h['title']} → {rec.get('path')}", "have": f"  ↻ already saved: {h['title']}",
                 "skipped": f"  – skipped {h['title']}: {rec.get('why')}", "failed": f"  ✗ {h['title']}: {rec.get('why')}"}[status])
        after = _raw_state(vault)
        new = {k for k in after if k not in before}
        changed = {k for k in before if k in after and before[k] != after[k]}
        reported = {s["path"] for s in saved}
        wiki_after = {pg["path"].name: _sha(pg["path"]) for pg in vault.page_meta_all()}
        checks = [
            {"check": "search returned results", "ok": bool(hits), "level": "error", "detail": f"{len(hits)} result(s)"},
            {"check": "every reported source is on disk", "ok": reported <= new and all(after[k][0] > 0 for k in reported & new),
             "level": "error", "detail": ", ".join(sorted(reported - new)) or f"{len(reported)} new file(s) in raw/"},
            {"check": "nothing unreported appeared in raw/", "ok": new <= reported, "level": "error", "detail": ", ".join(sorted(new - reported))},
            {"check": "no existing raw file changed", "ok": not changed, "level": "error", "detail": ", ".join(sorted(changed))},
            {"check": "wiki pages untouched (research never writes pages)", "ok": wiki_before == wiki_after, "level": "error",
             "detail": "" if wiki_before == wiki_after else "the wiki changed during research"},
            {"check": "something new was saved", "ok": bool(saved) or bool(have), "level": "warn" if have else "error",
             "detail": f"{len(saved)} new, {len(have)} already saved, {len(skipped)} skipped, {len(failed)} failed"},
        ]
        ok = all(c["ok"] for c in checks if c["level"] == "error")
        usd = float((cfg.get("search_prices") or {}).get(name, 0) or 0)
        res = {"run": rid, "query": query, "provider": name, "topic": topic or "", "ok": ok, "saved": saved, "have": have,
               "skipped": skipped, "failed": failed, "checks": checks, "searches": 1,
               "usage": f"1 search · ${usd:.3f}" if usd else "1 search · free (SearXNG)" if name == "searxng" else "1 search",
               "search_warn": search_warnings(vault, name, cfg)}
        d = vault.root / ".wisewiki" / "research"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{rid}.json").write_text(json.dumps({"at": stamp(), **res}, ensure_ascii=False, indent=1), "utf8")
        vault.log("research", query, f"- provider: {name}\n- saved: {len(saved)} new source(s) in raw/web (not ingested yet)\n" +
                  "".join(f"  - `{s['path']}` — {s['url']}\n" for s in saved) +
                  (f"- skipped {len(skipped)}, failed {len(failed)}, already saved {len(have)}\n" if skipped or failed or have else ""))
        log(f"{'✓' if ok else '✗'} research: {len(saved)} new source(s) saved to raw/web — nothing was added to the wiki yet")
        _post_hook(vault, "post-research", res, log)
        return res


# ── function API: each call builds the service and runs the method ──

def search_status(vault, *args, **kwargs):
    """What the viewer shows about research: provider, whether it is ready, and why not. (Same as Researcher(vault).search_status.)"""
    return Researcher(vault).search_status(*args, **kwargs)


def web_search(vault, *args, **kwargs):
    """One search request. Returns [{rank, title, url, snippet}]. Every request is metered. (Same as Researcher(vault).web_search.)"""
    return Researcher(vault).web_search(*args, **kwargs)


def _web_search(vault, *args, **kwargs):
    """See Researcher._web_search. (Same as Researcher(vault)._web_search.)"""
    return Researcher(vault)._web_search(*args, **kwargs)


def research(vault, *args, **kwargs):
    """Search the web and save the best results into raw/web/ with provenance. Never writes wiki pages. (Same as Researcher(vault).research.)"""
    return Researcher(vault).research(*args, **kwargs)
