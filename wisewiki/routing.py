"""wisewiki.routing: Routing profiles and the Router that picks a model per step."""

import datetime as dt
import json
import os
import threading
import time
import urllib.error
import urllib.request

from .llm import ANTHROPIC_VERSION, LLM, LLMError, TASKS, has_version, providers
from .metering import Meter, cost_of, period_start, price_for


# Routing profiles: one switch between local and cloud. "auto:X" = use X only when the content is too big for the
# local model's window (it would otherwise have to be condensed or truncated). A list = a fallback chain.
PROFILES = {
    "local":  "Everything on this machine. Nothing leaves it except URL fetches.",
    "auto":   "Local by default; the cloud model only steps in when a source or answer is too big for the local window.",
    "hybrid": "Cloud for the quality-critical steps (plan, write, answer, lint); local for the high-volume ones.",
    "cloud":  "Every step on the cloud model (private topics still stay local).",
    "custom": "Your own per-task routing from wisewiki.json → \"routing\".",
}


def profile_routing(cfg, name=None):
    """task -> routing value (str or list) for a profile."""
    name = name or cfg.get("profile") or "custom"
    c = cfg.get("cloud_provider", "claude")
    base = {t: "local" for t in TASKS}
    user = (cfg.get("profiles") or {}).get(name)
    if user:                                  # user-defined or overridden profile
        return {**base, **user}
    if not c and name in ("auto", "hybrid", "cloud"):   # every cloud provider was removed
        return base
    if name == "local":
        return base
    if name == "auto":
        return {**base, **{t: f"auto:{c}" for t in ("plan", "write", "source", "answer", "lint")}}
    if name == "hybrid":
        return {**base, **{t: c for t in ("plan", "write", "relate", "answer", "lint")}}
    if name == "cloud":
        return {t: c for t in TASKS}
    return {**base, **(cfg.get("routing") or {})}


def describe_route(value):
    if isinstance(value, list):
        return " → ".join(value)
    return str(value)


class Router:
    """Sends each task (condense, plan, write, source, select, answer, lint) to a provider.

    Order of precedence:
      1. private source/topic           → always 'local'
      2. per-run override (--llm, Model menu) → that provider
      3. the active profile's route for the task (provider, "auto:provider", or a fallback list)
    Then: cloud providers without a key are skipped, the per-run spending cap is honoured, and a failing
    provider falls through to the next one in the chain (and finally to 'local' if fallback_to_local).
    """

    def __init__(self, vault, override=None, topic=None, private=False, log=print, profile=None, op="run", label=""):
        self.cfg = vault.config()
        self.meter = Meter(vault)
        self.op, self.label = op, str(label)[:120]
        self.run = f"{op}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{os.getpid() % 1000}{threading.get_ident() % 1000}"
        self.task = None
        self.run_usd = 0.0
        self.by_prov = {}       # name -> [in, out, usd, unpriced]
        b = self.cfg.get("budget") or {}
        self.limits = {"day": float(b.get("daily_usd") or 0), "month": float(b.get("monthly_usd") or 0)}
        self.warn_at = float(b.get("warn_at") or 0.8)
        self.base = {k: (self.meter.spent(period_start(k)) if v else 0.0) for k, v in self.limits.items()}
        self.provs = providers(self.cfg, vault)
        self.override = override or None
        if self.override and self.override not in self.provs and self.override not in PROFILES \
                and self.override not in (self.cfg.get("profiles") or {}):
            raise LLMError(f"unknown provider or profile '{self.override}'. Providers: {', '.join(self.provs)}; "
                           f"profiles: {', '.join(PROFILES)}")
        if self.override and self.override not in self.provs:   # --llm hybrid → a profile for this run
            profile, self.override = self.override, None
        self.profile = profile or self.cfg.get("profile") or "custom"
        self.routing = profile_routing(self.cfg, self.profile)
        priv_topics = {str(t).lower() for t in self.cfg.get("private_topics") or []}
        self.private = bool(private) or (topic is not None and str(topic).lower() in priv_topics)
        self.log = log
        self.size = 0                       # chars of content for the current step (drives "auto:")
        self.clients = {}
        self.announced = set()
        self.warned = set()
        self.cap = float(self.cfg.get("max_cloud_usd_per_run") or 0)

    # ── resolution ──
    def local_window(self):
        return int(self.provs["local"].get("max_source_chars") or self.cfg["max_source_chars"])

    def candidates(self, task, force_local=False):
        if self.private or force_local:
            return ["local"]
        route = [self.override] if self.override else self.routing.get(task, "local")
        chain = route if isinstance(route, list) else [route]
        out = []
        for item in chain:
            name = str(item)
            if name.startswith("auto:"):
                name = name[5:] if self.size > self.local_window() else "local"
            if name not in self.provs:
                self._warn(f"unknown:{name}", f"  ⚠ routing names unknown provider '{name}' — skipped")
                continue
            p = self.provs[name]
            if p["cloud"] and not p.get("api_key"):
                self._warn(f"key:{name}", f"  ⚠ {name}: no API key ({p.get('api_key_env')}) — skipped")
                continue
            if p["cloud"]:
                blocked = self.cloud_blocked()
                if blocked:
                    self._warn("cap:" + blocked, f"  ⚠ {blocked} reached — continuing locally")
                    continue
            if name not in out:
                out.append(name)
        if "local" not in out and (not out or self.cfg.get("fallback_to_local", True)):
            out.append("local")
        return out

    def provider_for(self, task, force_local=False):
        return self.candidates(task, force_local)[0]

    def is_cloud(self, task):
        """True if ANY provider this task might use is cloud — used to filter private content conservatively."""
        return any(self.provs[n]["cloud"] for n in self.candidates(task))

    def _warn(self, key, msg):
        if key not in self.warned:
            self.warned.add(key)
            self.log(msg)

    def _client(self, name):
        if name not in self.clients:
            c = LLM(self.provs[name])
            c.on_call = lambda last, ms, name=name: self._record(name, last, ms)
            self.clients[name] = c
        return self.clients[name]

    # ── metering & budgets ──
    def cloud_blocked(self):
        """Why cloud calls must stop now (run cap / daily / monthly budget), or ''."""
        if self.cap and self.run_usd >= self.cap:
            return f"per-run cap ${self.cap:.2f}"
        for k, label in (("day", "daily"), ("month", "monthly")):
            lim = self.limits[k]
            if not lim:
                continue
            spent = self.base[k] + self.run_usd
            if spent >= lim:
                return f"{label} budget ${lim:.2f}"
            if spent >= lim * self.warn_at:
                self._warn(f"warn:{k}", f"  ⚠ {label} cloud spend ${spent:.2f} of ${lim:.2f} budget ({spent / lim:.0%})")
        return ""

    def _record(self, name, last, ms, ok=True, error=None):
        p = self.provs[name]
        usd, exact = cost_of(last, price_for(self.cfg, p, p["model"])) if last else (None, False)
        if not p["cloud"]:
            usd, exact = 0.0, True
        self.meter.record(run=self.run, op=self.op, label=self.label, task=self.task, provider=name, model=p["model"],
                          cloud=p["cloud"], **{k: (last or {}).get(k, 0) for k in ("in", "out", "cache_read", "cache_write", "reasoning")},
                          usd=None if usd is None else round(usd, 8), exact=exact, ms=ms, ok=ok, **({"error": error} if error else {}))
        agg = self.by_prov.setdefault(name, [0, 0, 0.0, 0])
        if last:
            agg[0] += last["in"] + last["cache_read"] + last["cache_write"]
            agg[1] += last["out"]
        agg[2] += usd or 0
        agg[3] += 1 if (ok and p["cloud"] and usd is None) else 0
        self.run_usd += usd or 0

    # ── calls ──
    def _run(self, task, fn, force_local=False):
        chain = self.candidates(task, force_local)
        err = None
        for i, name in enumerate(chain):
            p = self.provs[name]
            if (name, task) not in self.announced:
                self.announced.add((name, task))
                route = self.routing.get(task, "")
                is_auto = not self.override and any(str(r).startswith("auto:") for r in (route if isinstance(route, list) else [route]))
                why = f" — {self.size:,} chars is over the local window" if is_auto and p["cloud"] else ""
                self.log(f"  · {task}: {name} ({p['model']}{', cloud' if p['cloud'] else ''}){why}")
            self.task = task
            try:
                return fn(self._client(name))
            except LLMError as e:
                self._record(name, None, 0, ok=False, error=str(e)[:300])
                err = e
                if i + 1 < len(chain):
                    self.log(f"  ⚠ {e} — trying {chain[i + 1]} for {task}")
        raise err

    def chat(self, task, system, user, force_local=False):
        return self._run(task, lambda c: c.chat(system, user), force_local)

    def json(self, task, system, user, force_local=False):
        return self._run(task, lambda c: c.json(system, user), force_local)

    # ── accounting ──
    def spent(self):
        return self.run_usd

    def report(self):
        """One line per provider used this run: tokens and cost."""
        parts = []
        for name, (i, o, usd, unpriced) in self.by_prov.items():
            if not (i or o):
                continue
            s = f"{name} {i:,} in / {o:,} out tokens"
            if self.provs[name]["cloud"]:
                s += f" ≈ ${usd:.4f}" + (" (+ unpriced calls: add the model to \"prices\")" if unpriced else "")
            parts.append(s)
        return "; ".join(parts)


def list_models(p, timeout=10):
    """Model IDs a provider offers (free metadata call)."""
    client = LLM(p)
    base = p["base_url"].rstrip("/")
    headers = {}
    if p["backend"] == "ollama":
        url = base + "/api/tags"
    elif p["backend"] == "anthropic":
        url = base + ("/models" if base.endswith("/v1") else "/v1/models")
        headers = {"x-api-key": p.get("api_key", ""), "anthropic-version": p.get("anthropic_version", ANTHROPIC_VERSION)}
    else:
        url = base + ("/models" if has_version(base) else "/v1/models")
        if p.get("api_key"):
            headers["Authorization"] = "Bearer " + p["api_key"]
    if p.get("cloud") and not p.get("api_key"):
        raise LLMError(f"{p['name']}: add an API key ({p.get('api_key_env')}) to list its models")
    try:
        with client.opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            data = json.loads(r.read().decode("utf8"))
    except urllib.error.HTTPError as e:
        raise LLMError(f"{p['name']}: listing models returned {e.code}: {e.read().decode('utf8', 'ignore')[:200]}")
    except Exception as e:
        raise LLMError(f"{p['name']}: cannot list models: {e}")
    if p["backend"] == "ollama":
        names = [m.get("name") or m.get("model") for m in data.get("models", [])]
    else:
        names = [m.get("id") for m in data.get("data", [])]
    return sorted(n for n in names if n)


def test_provider(p, vault=None):
    """A tiny real call (a few tokens) to check key, model and network. Metered as op 'test'."""
    t0 = time.time()
    client = LLM(p)
    if vault is not None:
        cfg = vault.config()
        def rec(last, ms):
            usd, exact = cost_of(last, price_for(cfg, p, p["model"])) if p["cloud"] else (0.0, True)
            Meter(vault).record(run=f"test-{int(t0)}", op="test", label=f"test {p['name']}", task="test", provider=p["name"],
                                model=p["model"], cloud=p["cloud"], **{k: last.get(k, 0) for k in ("in", "out", "cache_read", "cache_write", "reasoning")},
                                usd=usd, exact=exact, ms=ms, ok=True)
        client.on_call = rec
    out = client.chat("You are a connectivity check.", "Reply with exactly: OK")
    return {"ok": True, "reply": out[:80], "seconds": round(time.time() - t0, 2)}
