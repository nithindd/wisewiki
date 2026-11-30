"""wisewiki.settings: Saving settings, provider management and API keys."""

import json
import os
import re

from .llm import (
    PROVIDER_FIELDS, PROVIDER_PRESETS, PROVIDER_TEMPLATES, RESERVED_NAMES, TASKS, is_local_url, providers
)
from .metering import _clean_search_limits
from .routing import PROFILES
from .util import VaultService


def _check_provider(name, pv):
    if pv.get("backend") not in ("ollama", "openai", "anthropic"):
        raise ValueError("backend must be ollama, openai (any OpenAI-compatible server) or anthropic")
    url = str(pv.get("base_url") or "")
    if not re.match(r"^https?://[^\s/]+", url):
        raise ValueError(f"{name}: base URL must start with http:// or https://")
    env = pv.get("api_key_env")
    if env and not re.match(r"^[A-Z][A-Z0-9_]{2,63}$", env):
        raise ValueError(f"{name}: key variable must look like MY_API_KEY")
    for k in ("max_tokens", "max_source_chars", "num_ctx"):
        if k in pv and pv[k] not in (None, ""):
            pv[k] = int(pv[k])
            if pv[k] <= 0:
                raise ValueError(f"{k} must be positive")


class Settings(VaultService):
    """This vault's settings, model providers and API keys.

    Get one with vault.settings; the module-level functions below do the same for code written before the package."""

    def save_config(self, updates):
        """Merge whitelisted settings into vault/wisewiki.json (keeps everything else as written)."""
        vault = self.vault
        f = vault.root / "wisewiki.json"
        cfg = json.loads(f.read_text("utf8")) if f.exists() else {}
        allowed = {"profile", "cloud_provider", "routing", "private_topics", "fallback_to_local", "max_cloud_usd_per_run", "budget", "prices",
                   "model", "backend", "base_url", "max_source_chars", "num_ctx", "ocr", "ocr_lang", "ocr_provider", "ocr_max_pages",
                   "ocr_min_confidence", "embed_model", "embed_provider", "search_index", "relations", "relation_types",
                   "research_provider", "searxng_url", "research_results", "research_min_chars", "research_allow", "research_block",
                   "search_prices", "stale_days", "vision_provider", "describe_images", "describe_max_images", "describe_min_bytes",
                   "graph_expand", "graph_weight", "graph_weights",
                   "deep_workers", "search_concurrency", "deep_per_round", "deep_max_sources", "deep_max_rounds", "deep_max_usd"}
        for k, v in updates.items():
            if k == "providers":
                provs = cfg.setdefault("providers", {})
                for name, pv in (v or {}).items():
                    if not re.match(r"^[a-z][a-z0-9_-]{0,31}$", name):
                        raise ValueError(f"bad provider name {name!r}")
                    clean = {kk: vv for kk, vv in (pv or {}).items() if kk in PROVIDER_FIELDS}
                    provs[name] = {**provs.get(name, {}), **clean}
            elif k in allowed:
                if k == "profile" and v not in PROFILES and v not in (cfg.get("profiles") or {}):
                    raise ValueError(f"unknown profile {v!r}")
                if k == "routing":
                    v = {t: r for t, r in (v or {}).items() if t in TASKS}
                if k == "budget":
                    sl = _clean_search_limits((v or {}).get("search"))
                    v = {kk: max(0.0, float(vv)) for kk, vv in (v or {}).items() if kk in ("daily_usd", "monthly_usd", "warn_at")}
                    if sl:
                        v["search"] = sl
                if k == "prices":
                    v = {str(m): [float(a), float(b)] for m, (a, b) in (v or {}).items()}
                cfg[k] = v
            else:
                raise ValueError(f"setting {k!r} cannot be changed here")
        if vault.library and "budget" in updates:      # budgets are shared by all notebooks
            d = vault.library.data()
            d["budget"] = cfg.pop("budget")
            vault.library.save(d)
        f.write_text(json.dumps(cfg, indent=2) + "\n", "utf8")
        return cfg

    def _read_cfg(self):
        vault = self.vault
        f = vault.root / "wisewiki.json"
        return f, (json.loads(f.read_text("utf8")) if f.exists() else {})

    def provider_listing(self):
        """Every configured provider with what the Models panel and `provider list` show."""
        vault = self.vault
        cfg = vault.config()
        out = []
        for name, p in providers(cfg, vault).items():
            out.append({"name": name, "label": p.get("label") or name, "backend": p["backend"], "base_url": p.get("base_url", ""),
                        "model": p.get("model", ""), "cloud": p["cloud"], "key_env": p.get("api_key_env", ""),
                        "key": bool(p.get("api_key")) if p["cloud"] else None, "preset": bool(p.get("preset")),
                        "default_local": name == "local", "removable": name != "local",
                        "max_source_chars": p.get("max_source_chars") or (cfg["max_source_chars"] if name == "local" else None)})
        lp = cfg.get("local_provider")
        for row in out:                       # the named twin of the default local server
            if lp and row["name"] == lp:
                row["is_default_local"] = True
        return out

    def add_provider(self, name, template="custom", fields=None):
        """Add a provider (local or cloud) from a template, with optional overrides. Returns its name."""
        vault = self.vault
        name = str(name or template or "").strip().lower()
        if not re.match(r"^[a-z][a-z0-9_-]{0,31}$", name):
            raise ValueError("name: lower-case letters, digits, - and _ (start with a letter)")
        if name in RESERVED_NAMES:
            raise ValueError(f"'{name}' is reserved — pick another name")
        if template not in PROVIDER_TEMPLATES:
            raise ValueError(f"unknown template '{template}'. Templates: {', '.join(PROVIDER_TEMPLATES)}")
        f, cfg = self._read_cfg()
        removed = cfg.get("removed_providers") or []
        exists = (name in (cfg.get("providers") or {})) or (name in PROVIDER_PRESETS and name not in removed)
        if exists:
            raise ValueError(f"a provider named '{name}' already exists — edit it instead")
        tpl = {k: v for k, v in PROVIDER_TEMPLATES[template].items() if k != "kind"}
        pv = {**tpl, **{k: v for k, v in (fields or {}).items() if k in PROVIDER_FIELDS and v not in (None, "")}}
        pv["template"] = template
        kind = PROVIDER_TEMPLATES[template]["kind"]
        if "cloud" not in (fields or {}):
            if kind in ("local", "cloud"):
                pv["cloud"] = kind == "cloud"
            else:
                pv.pop("cloud", None)                          # decided by the URL (localhost / LAN = local)
        if pv.get("cloud") or (kind == "any" and pv.get("base_url") and not is_local_url(pv["base_url"])):
            pv.setdefault("api_key_env", re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_API_KEY")
        _check_provider(name, pv)
        if name in removed:                                    # re-adding a preset you removed earlier
            cfg["removed_providers"] = [n for n in removed if n != name]
        if name in PROVIDER_PRESETS and template == name:      # a preset: store only what differs
            pv = {k: v for k, v in pv.items() if PROVIDER_PRESETS[name].get(k) != v and k not in ("label", "template", "cloud")}
        cfg.setdefault("providers", {})[name] = pv
        f.write_text(json.dumps(cfg, indent=2) + "\n", "utf8")
        return name

    def update_provider(self, name, fields):
        """Change a provider's URL, model, backend, key variable or limits. 'local' edits the default local server."""
        vault = self.vault
        fields = {k: v for k, v in (fields or {}).items() if k in PROVIDER_FIELDS and k != "template"}
        f, cfg = self._read_cfg()
        if name == "local":
            cur = {"backend": vault.config()["backend"], "base_url": vault.config()["base_url"]}
            merged = {**cur, **{k: v for k, v in fields.items() if k in ("backend", "base_url")}}
            _check_provider(name, {**merged, **{k: v for k, v in fields.items() if k in ("max_source_chars", "num_ctx")}})
            for k in ("backend", "base_url", "model", "max_source_chars", "num_ctx"):
                if k in fields and fields[k] not in (None, ""):
                    cfg[k] = int(fields[k]) if k in ("max_source_chars", "num_ctx") else fields[k]
            if fields.get("label"):
                cfg["local_label"] = str(fields["label"])[:60]
            if any(k in fields for k in ("backend", "base_url")):
                cfg.pop("local_provider", None)        # no longer the same server as the named one
        else:
            provs = providers(vault.config(), vault)
            if name not in provs:
                raise ValueError(f"unknown provider '{name}'")
            cur = {k: provs[name].get(k) for k in ("backend", "base_url", "api_key_env") if provs[name].get(k)}
            _check_provider(name, {**cur, **fields})
            entry = cfg.setdefault("providers", {}).setdefault(name, {})
            for k, v in fields.items():
                if v in (None, ""):
                    entry.pop(k, None)
                else:
                    entry[k] = v
            if cfg.get("local_provider") == name:      # it is also the default local server: keep them in step
                for k in ("backend", "base_url", "model", "max_source_chars", "num_ctx"):
                    if fields.get(k) not in (None, ""):
                        cfg[k] = int(fields[k]) if k in ("max_source_chars", "num_ctx") else fields[k]
        f.write_text(json.dumps(cfg, indent=2) + "\n", "utf8")
        return name

    def remove_provider(self, name, forget_key=False):
        """Remove a provider. Routes and the cloud choice that named it fall back to local. Returns what changed."""
        vault = self.vault
        if name == "local":
            raise ValueError("'local' is the default local server — point it at another one instead (provider use-local NAME)")
        provs = providers(vault.config(), vault)
        if name not in provs:
            raise ValueError(f"unknown provider '{name}'")
        env = provs[name].get("api_key_env")
        f, cfg = self._read_cfg()
        (cfg.get("providers") or {}).pop(name, None)
        if name in PROVIDER_PRESETS:
            cfg["removed_providers"] = sorted(set(cfg.get("removed_providers") or []) | {name})
        changed = []
        routing = cfg.get("routing") or {}
        for task, r in list(routing.items()):
            chain = r if isinstance(r, list) else [r]
            kept = [x for x in chain if str(x).removeprefix("auto:") != name]
            if kept != chain:
                changed.append(task)
                if not kept:
                    routing.pop(task)
                else:
                    routing[task] = kept if isinstance(r, list) else kept[0]
        if cfg.get("cloud_provider", "claude") == name:
            rest = [n for n, p in provs.items() if p["cloud"] and n != name]
            cfg["cloud_provider"] = rest[0] if rest else ""
            changed.append("cloud model → " + (cfg["cloud_provider"] or "none (everything runs locally)"))
        if cfg.get("local_provider") == name:
            cfg.pop("local_provider")
        f.write_text(json.dumps(cfg, indent=2) + "\n", "utf8")
        if forget_key and env:
            self.save_secret(env, "")
        return {"removed": name, "changed": changed, "key_forgotten": bool(forget_key and env)}

    def use_local_provider(self, name):
        """Make a local provider (e.g. lmstudio) the default 'local' one that every local step uses.
        The previous default is kept as its own named provider so you can switch back."""
        vault = self.vault
        cfg_now = vault.config()
        provs = providers(cfg_now, vault)
        if name not in provs or name == "local":
            raise ValueError(f"unknown provider '{name}'")
        p = provs[name]
        if p["cloud"]:
            raise ValueError(f"'{name}' is a cloud provider — the default local model must run on this machine")
        if not p.get("model"):
            raise ValueError(f"'{name}' has no model yet — pick one first")
        f, cfg = self._read_cfg()
        prev = cfg_now.get("local_provider")
        if not prev or prev not in provs:                      # keep the old default reachable by name
            old = {"backend": cfg_now["backend"], "base_url": cfg_now["base_url"], "model": cfg_now["model"]}
            if not any(q.get("base_url") == old["base_url"] and q.get("backend") == old["backend"] and n != "local"
                       for n, q in provs.items()):
                keep = "ollama" if old["backend"] == "ollama" else "local-previous"
                n = 2
                while keep in provs or keep in RESERVED_NAMES:
                    keep = f"{'ollama' if old['backend'] == 'ollama' else 'local-previous'}-{n}"; n += 1
                cfg.setdefault("providers", {})[keep] = {**old, "label": cfg_now.get("local_label") or provs["local"]["label"],
                                                         "cloud": False, "template": "ollama" if old["backend"] == "ollama" else "custom"}
        cfg.update({"backend": p["backend"], "base_url": p["base_url"], "model": p["model"], "local_provider": name,
                    "local_label": p.get("label") or name})
        for k in ("max_source_chars", "num_ctx"):
            if p.get(k):
                cfg[k] = int(p[k])
        f.write_text(json.dumps(cfg, indent=2) + "\n", "utf8")
        return name

    def save_secret(self, env, value):
        """Store an API key in <library>/.secrets.json (shared by all notebooks; git-ignored, never served). Empty value removes it."""
        vault = self.vault
        if not re.match(r"^[A-Z][A-Z0-9_]{2,63}$", env or ""):
            raise ValueError("bad variable name")
        f = (vault.library.home if vault.library else vault.root) / ".secrets.json"
        data = json.loads(f.read_text("utf8")) if f.exists() else {}
        if value:
            data[env] = value.strip()
        else:
            data.pop(env, None)
        f.write_text(json.dumps(data, indent=2) + "\n", "utf8")
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass


# ── function API: each call builds the service and runs the method ──

def save_config(vault, *args, **kwargs):
    """Merge whitelisted settings into vault/wisewiki.json (keeps everything else as written). (Same as Settings(vault).save_config.)"""
    return Settings(vault).save_config(*args, **kwargs)


def _read_cfg(vault, *args, **kwargs):
    """See Settings._read_cfg. (Same as Settings(vault)._read_cfg.)"""
    return Settings(vault)._read_cfg(*args, **kwargs)


def provider_listing(vault, *args, **kwargs):
    """Every configured provider with what the Models panel and `provider list` show. (Same as Settings(vault).provider_listing.)"""
    return Settings(vault).provider_listing(*args, **kwargs)


def add_provider(vault, *args, **kwargs):
    """Add a provider (local or cloud) from a template, with optional overrides. Returns its name. (Same as Settings(vault).add_provider.)"""
    return Settings(vault).add_provider(*args, **kwargs)


def update_provider(vault, *args, **kwargs):
    """Change a provider's URL, model, backend, key variable or limits. 'local' edits the default local server. (Same as Settings(vault).update_provider.)"""
    return Settings(vault).update_provider(*args, **kwargs)


def remove_provider(vault, *args, **kwargs):
    """Remove a provider. Routes and the cloud choice that named it fall back to local. Returns what changed. (Same as Settings(vault).remove_provider.)"""
    return Settings(vault).remove_provider(*args, **kwargs)


def use_local_provider(vault, *args, **kwargs):
    """Make a local provider (e.g. lmstudio) the default 'local' one that every local step uses. (Same as Settings(vault).use_local_provider.)"""
    return Settings(vault).use_local_provider(*args, **kwargs)


def save_secret(vault, *args, **kwargs):
    """Store an API key in <library>/.secrets.json (shared by all notebooks; git-ignored, never served). Empty value removes it. (Same as Settings(vault).save_secret.)"""
    return Settings(vault).save_secret(*args, **kwargs)
