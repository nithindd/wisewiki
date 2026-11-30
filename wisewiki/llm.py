"""wisewiki.llm: Model providers (Ollama, OpenAI-compatible, Claude, OpenAI, Grok) and the LLM client."""

import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from .util import extract_json


# ───────────────────────────── LLM providers & routing ─────────────────────────────

class LLMError(RuntimeError):
    pass


# Cloud presets. Model IDs change often: override them in wisewiki.json → "providers".
# Prices are USD per million tokens (input, output), used only for the cost estimate in the log.
PROVIDER_PRESETS = {
    "claude": {"backend": "anthropic", "base_url": "https://api.anthropic.com", "model": "claude-sonnet-5-5",
               "api_key_env": "ANTHROPIC_API_KEY", "max_tokens": 16000, "max_source_chars": 150000},
    "openai": {"backend": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-6.2-sol",
               "api_key_env": "OPENAI_API_KEY", "max_tokens": 16000, "max_source_chars": 150000},
    "grok":   {"backend": "openai", "base_url": "https://api.x.ai/v1", "model": "grok-4.7",
               "api_key_env": "XAI_API_KEY", "max_tokens": 16000, "max_source_chars": 150000},
}
# USD per 1M tokens (input, output) — standard tier, from each provider's pricing page (Nov 2026).
# Matched by longest model-ID prefix; override or extend with wisewiki.json → "prices": {"model-id": [in, out]}.
PRICES = {
    "claude-fable-5-2": [8.0, 40.0], "claude-opus-5-5": [4.0, 20.0], "claude-sonnet-5-5": [2.0, 10.0],
    "claude-haiku-5-5": [0.10, 0.50],
    "gpt-6.2-astra": [8.0, 40.0], "gpt-6.2-sol": [2.0, 10.0],
    "grok-4.7": [2.0, 6.0],
}
# Starting points for "add a provider". Local servers need no key; cloud ones read <NAME>_API_KEY.
# Model is left blank where IDs change often: pick one from the provider's own list after adding it.
PROVIDER_TEMPLATES = {
    "ollama":     {"kind": "local", "label": "Ollama", "backend": "ollama", "base_url": "http://localhost:11434", "model": "llama3.1:8b"},
    "lmstudio":   {"kind": "local", "label": "LM Studio", "backend": "openai", "base_url": "http://127.0.0.1:1234/v1", "model": ""},
    "llamacpp":   {"kind": "local", "label": "llama.cpp server", "backend": "openai", "base_url": "http://127.0.0.1:8080/v1", "model": ""},
    "vllm":       {"kind": "local", "label": "vLLM", "backend": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": ""},
    "jan":        {"kind": "local", "label": "Jan", "backend": "openai", "base_url": "http://127.0.0.1:1337/v1", "model": ""},
    "localai":    {"kind": "local", "label": "LocalAI", "backend": "openai", "base_url": "http://127.0.0.1:8080/v1", "model": ""},
    "claude":     {"kind": "cloud", "label": "Anthropic Claude", **PROVIDER_PRESETS["claude"]},
    "openai":     {"kind": "cloud", "label": "OpenAI", **PROVIDER_PRESETS["openai"]},
    "grok":       {"kind": "cloud", "label": "xAI Grok", **PROVIDER_PRESETS["grok"]},
    "gemini":     {"kind": "cloud", "label": "Google Gemini (OpenAI-compatible)", "backend": "openai",
                   "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "", "api_key_env": "GEMINI_API_KEY"},
    "mistral":    {"kind": "cloud", "label": "Mistral", "backend": "openai", "base_url": "https://api.mistral.ai/v1", "model": "",
                   "api_key_env": "MISTRAL_API_KEY"},
    "groq":       {"kind": "cloud", "label": "Groq", "backend": "openai", "base_url": "https://api.groq.com/openai/v1", "model": "",
                   "api_key_env": "GROQ_API_KEY"},
    "openrouter": {"kind": "cloud", "label": "OpenRouter", "backend": "openai", "base_url": "https://openrouter.ai/api/v1", "model": "",
                   "api_key_env": "OPENROUTER_API_KEY"},
    "deepseek":   {"kind": "cloud", "label": "DeepSeek", "backend": "openai", "base_url": "https://api.deepseek.com/v1", "model": "",
                   "api_key_env": "DEEPSEEK_API_KEY"},
    "custom":     {"kind": "any", "label": "Other OpenAI-compatible server", "backend": "openai", "base_url": "", "model": ""},
}
PROVIDER_FIELDS = ("label", "backend", "base_url", "model", "api_key_env", "max_tokens", "max_source_chars", "num_ctx", "price", "cloud", "template")
RESERVED_NAMES = {"local", "auto", "hybrid", "cloud", "custom", "none", "default"}
TASKS = ["condense", "plan", "write", "source", "relate", "select", "answer", "lint"]
ANTHROPIC_VERSION = "2026-10-21"   # this API version rejects temperature/top_p/top_k, so none are sent


def has_version(base):
    """True when a base URL already ends in an API version or route (…/v1, …/v1beta/openai, …/api/v1)."""
    return bool(re.search(r"/v\d[\w.]*(/openai)?$|/openai$", base.rstrip("/")))


def is_local_url(url):
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local") or host.startswith("192.168.") or host.startswith("10.")


def providers(cfg, vault=None):
    """name -> provider dict. 'local' comes from the top-level backend/base_url/model keys."""
    out = {"local": {"backend": cfg["backend"], "base_url": cfg["base_url"], "model": cfg["model"],
                     "api_key": cfg.get("api_key", ""), "temperature": cfg["temperature"], "num_ctx": cfg["num_ctx"],
                     "label": cfg.get("local_label") or {"ollama": "Ollama"}.get(cfg["backend"], "Local server"),
                     "is": cfg.get("local_provider") or ""}}
    removed = set(cfg.get("removed_providers") or [])
    for name, p in PROVIDER_PRESETS.items():
        if name not in removed:
            out[name] = {**p, "label": PROVIDER_TEMPLATES[name]["label"], "preset": True}
    for name, p in (cfg.get("providers") or {}).items():
        if name in removed or name == "local":
            continue
        out[name] = {**out.get(name, {}), **p}
        if "temperature" in p:
            out[name]["explicit"] = ["temperature"]
    secrets = vault.secrets() if vault else {}
    for name, p in out.items():
        p["name"] = name
        # "cloud" can be forced in config (e.g. a self-hosted gateway on your LAN that forwards to a cloud API)
        p["cloud"] = bool(p["cloud"]) if "cloud" in p else not is_local_url(p.get("base_url", ""))
        if not p.get("api_key") and p.get("api_key_env"):
            p["api_key"] = os.environ.get(p["api_key_env"]) or secrets.get(p["api_key_env"], "")
        p.setdefault("timeout_seconds", cfg["timeout_seconds"])
    return out


class LLM:
    """One provider: Ollama, any OpenAI-compatible server (local or cloud: OpenAI, xAI Grok…), or Anthropic Claude."""

    def __init__(self, p):
        self.p = p
        self.name = p.get("name", "local")
        self.usage = [0, 0]  # input, output tokens (running total)
        self.last = {}        # usage of the most recent call: in, out, cache_read, cache_write, reasoning, usd (exact, if the API reports it)
        self.on_call = None   # callback(last_usage, ms) after every successful call — used by the meter
        # never send local LLM traffic through a system proxy
        local_host = is_local_url(p.get("base_url", ""))
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if local_host else urllib.request.build_opener()

    def _post(self, url, body, headers):
        p = self.p
        last = None
        for attempt in range(4):
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
            try:
                with self.opener.open(req, timeout=float(p.get("timeout_seconds", 900))) as r:
                    return json.loads(r.read().decode("utf8"))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf8", "ignore")[:500]
                if e.code in (429, 500, 502, 503, 504, 529) and attempt < 3:   # rate limit / overload: back off
                    time.sleep(2 ** attempt * 2)
                    last = f"{e.code}: {detail}"
                    continue
                # some cloud models reject sampling params — drop them once and retry
                if e.code == 400 and attempt == 0 and any(k in body for k in ("temperature", "top_p")) and \
                        re.search(r"temperature|top_p|unsupported", detail, re.I):
                    body = {k: v for k, v in body.items() if k not in ("temperature", "top_p")}
                    continue
                hint = ""
                if p["backend"] == "ollama" and e.code == 404:
                    hint = f"  (try: ollama pull {p['model']})"
                elif e.code in (401, 403):
                    hint = f"  (check {p.get('api_key_env') or 'the API key'} for provider '{self.name}')"
                elif e.code == 404:
                    hint = f"  (is model '{p['model']}' correct for provider '{self.name}'?)"
                raise LLMError(f"{self.name}: server returned {e.code}: {detail}{hint}")
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
                if p.get("cloud"):
                    raise LLMError(f"{self.name}: cannot reach {url}: {e}")
                hint = ("Start Ollama (`ollama serve`) and pull a model (`ollama pull " + p["model"] + "`)."
                        if p["backend"] == "ollama" else "Start your local OpenAI-compatible server.")
                raise LLMError(f"Cannot reach local LLM at {url}: {e}. {hint}")
        raise LLMError(f"{self.name}: gave up after retries ({last})")

    def chat(self, system, user, json_mode=False, images=None):
        t0 = time.time()
        out = self._chat(system, user, json_mode, images or [])
        if self.on_call:
            self.on_call(self.last, int((time.time() - t0) * 1000))
        return out

    def _chat(self, system, user, json_mode=False, images=()):
        p = self.p
        b64 = [(base64.b64encode(d).decode("ascii"), mime) for d, mime in images]
        if p.get("cloud") and not p.get("api_key"):
            raise LLMError(f"{self.name}: no API key — set the {p.get('api_key_env', 'API key')} environment variable "
                           f"or add it to .secrets.json in the wisewiki folder")
        base = p["base_url"].rstrip("/")
        headers = {"Content-Type": "application/json"}
        if p["backend"] == "ollama":
            url = base + "/api/chat"
            body = {"model": p["model"], "stream": False,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": user, **({"images": [x for x, _ in b64]} if b64 else {})}],
                    "options": {"temperature": p.get("temperature", 0.2), "num_ctx": int(p.get("num_ctx", 16384))}}
            if json_mode:
                body["format"] = "json"
            data = self._post(url, body, headers)
            out = (data.get("message") or {}).get("content", "")
            self._count(data.get("prompt_eval_count"), data.get("eval_count"))
        elif p["backend"] == "anthropic":
            url = base + ("/messages" if base.endswith("/v1") else "/v1/messages")
            headers.update({"x-api-key": p["api_key"], "anthropic-version": p.get("anthropic_version", ANTHROPIC_VERSION)})
            body = {"model": p["model"], "max_tokens": int(p.get("max_tokens", 16000)), "system": system,
                    "messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": m, "data": x}}
                                                              for x, m in b64] + [{"type": "text", "text": user}] if b64 else user}]}
            data = self._post(url, body, headers)
            out = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
            u = data.get("usage") or {}
            # thinking tokens are already inside output_tokens; cache reads/writes are reported separately
            self._count(u.get("input_tokens"), u.get("output_tokens"),
                        cache_read=u.get("cache_read_input_tokens"), cache_write=u.get("cache_creation_input_tokens"),
                        reasoning=(u.get("output_tokens_details") or {}).get("thinking_tokens"))
            if data.get("stop_reason") == "max_tokens":
                print(f"warning: {self.name} hit max_tokens; raise providers.{self.name}.max_tokens", file=sys.stderr)
        else:  # OpenAI-compatible: OpenAI, xAI Grok, LM Studio, llama.cpp, vLLM, Jan…
            url = base + ("/chat/completions" if has_version(base) else "/v1/chat/completions")
            if p.get("api_key"):
                headers["Authorization"] = "Bearer " + p["api_key"]
            content = ([{"type": "text", "text": user}] + [{"type": "image_url", "image_url": {"url": f"data:{m};base64,{x}"}}
                                                           for x, m in b64]) if b64 else user
            body = {"model": p["model"], "stream": False,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
            if not p.get("cloud") or "temperature" in (p.get("explicit") or ()):
                body["temperature"] = p.get("temperature", 0.2)   # cloud reasoning models often reject it
            data = self._post(url, body, headers)
            out = data["choices"][0]["message"].get("content") or ""
            u = data.get("usage") or {}
            pin, cout = u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0
            reasoning = (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
            cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            # OpenAI counts reasoning inside completion_tokens; xAI reports it on top (total > prompt + completion)
            extra = reasoning if (u.get("total_tokens") or 0) >= pin + cout + reasoning > pin + cout else 0
            exact = u["cost_in_usd_ticks"] / 1e10 if isinstance(u.get("cost_in_usd_ticks"), (int, float)) else None
            self._count(pin - cached, cout + extra, cache_read=cached, reasoning=reasoning, usd=exact)
        return re.sub(r"(?s)<think>.*?</think>", "", out or "").strip()

    def _count(self, tin, tout, cache_read=0, cache_write=0, reasoning=0, usd=None):
        self.last = {"in": int(tin or 0), "out": int(tout or 0), "cache_read": int(cache_read or 0),
                     "cache_write": int(cache_write or 0), "reasoning": int(reasoning or 0), "usd": usd}
        self.usage[0] += self.last["in"] + self.last["cache_read"] + self.last["cache_write"]
        self.usage[1] += self.last["out"]

    def json(self, system, user):
        out = self.chat(system, user, json_mode=True)
        try:
            return extract_json(out)
        except ValueError:
            out = self.chat(system, user + "\n\nYour previous reply was not valid JSON. Reply with ONLY the JSON object.", json_mode=True)
            return extract_json(out)

    def embed(self, texts):
        """Embedding vectors for a list of texts (Ollama /api/embed or OpenAI-compatible /embeddings).
        Returns (vectors, input_tokens)."""
        p = self.p
        base = p["base_url"].rstrip("/")
        headers = {"Content-Type": "application/json"}
        if p["backend"] == "ollama":
            data = self._post(base + "/api/embed", {"model": p["model"], "input": texts}, headers)
            vecs = data.get("embeddings") or []
            used = int(data.get("prompt_eval_count") or 0)
        elif p["backend"] == "openai":
            if p.get("api_key"):
                headers["Authorization"] = f"Bearer {p['api_key']}"
            data = self._post(base + ("/embeddings" if has_version(base) else "/v1/embeddings"), {"model": p["model"], "input": texts}, headers)
            vecs = [d["embedding"] for d in sorted(data.get("data") or [], key=lambda d: d.get("index", 0))]
            used = int((data.get("usage") or {}).get("prompt_tokens") or 0)
        else:
            raise LLMError(f"{p['name']} ({p['backend']}) has no embeddings API — pick an Ollama or OpenAI-compatible provider")
        if len(vecs) != len(texts):
            raise LLMError(f"embedding server returned {len(vecs)} vectors for {len(texts)} texts")
        return vecs, used

    def ping(self):
        p = self.p
        if p.get("cloud"):  # don't spend money on a health check
            return (bool(p.get("api_key")), "API key set" if p.get("api_key") else f"no API key ({p.get('api_key_env')})")
        base = p["base_url"].rstrip("/")
        url = base + "/api/tags" if p["backend"] == "ollama" else base + ("/models" if has_version(base) else "/v1/models")
        try:
            with self.opener.open(url, timeout=3) as r:
                data = json.loads(r.read().decode())
            names = [m.get("name") or m.get("model") for m in data.get("models", [])] or [m.get("id") for m in data.get("data", [])]
            return True, names
        except Exception as e:
            return False, str(e)
