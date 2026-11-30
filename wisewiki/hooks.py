"""wisewiki.hooks: User hook scripts run on events (opt-in, fingerprinted)."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import config
from .util import _sha, stamp
from .util import VaultService


# ───────────────────────────── hooks ─────────────────────────────
# Scripts in <notebook>/.wisewiki/hooks/ named after an event (post-ingest.py, post-lint-backup.sh …) get the run as
# JSON on stdin. A notebook folder can arrive by sync or download, so a script NEVER runs until you enable it from the
# command line (`wisewiki.py hooks enable`); its fingerprint is recorded and a changed script stops running until
# re-enabled. pre-ingest may veto a file (non-zero exit) or replace its text (print {"text": "..."}).

HOOK_EVENTS = ("pre-ingest", "post-ingest", "post-query", "post-lint", "post-research", "post-output")
_HOOK_WARNED = set()


def _hooks_trust_file():
    return Path(config.LIB_HOME).resolve() / "hooks-trust.json"


def hooks_trust(vault=None):
    f = _hooks_trust_file()
    try:
        data = json.loads(f.read_text("utf8")) if f.exists() else {}
    except ValueError:
        data = {}
    return data.get(str(vault.root.resolve()), {}) if vault is not None else data


def _hook_cmd(f):
    ext = f.suffix.lower()
    if ext == ".py":
        return [sys.executable, str(f)]
    if ext == ".sh":
        return ["sh", str(f)]
    if ext == ".ps1":
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(f)]
    if ext in (".bat", ".cmd"):
        return ["cmd", "/c", str(f)]
    if ext in (".js", ".mjs"):
        return ["node", str(f)]
    return [str(f)] if os.access(f, os.X_OK) else None


class Hooks(VaultService):
    """User scripts in .wisewiki/hooks/ that run on events, once trusted from a terminal.

    Get one with vault.hooks; the module-level functions below do the same for code written before the package."""

    def hook_scripts(self, event=None):
        vault = self.vault
        d = vault.root / ".wisewiki" / "hooks"
        if not d.is_dir():
            return []
        out = []
        for f in sorted(d.iterdir()):
            if not f.is_file() or f.name.startswith(".") or f.suffix in (".md", ".txt", ".json", ".log"):
                continue
            ev = next((e for e in HOOK_EVENTS if f.stem == e or f.stem.startswith(e + "-") or f.stem.startswith(e + ".")), None)
            if ev and (event is None or ev == event):
                out.append((ev, f))
        return out

    def hooks_status(self):
        vault = self.vault
        trust = hooks_trust(vault)
        return [{"event": ev, "script": f.name, "enabled": trust.get(f.name) == _sha(f),
                 "changed": f.name in trust and trust[f.name] != _sha(f)} for ev, f in self.hook_scripts()]

    def hooks_set(self, names=None, enable=True):
        """Enable (record the fingerprint of) or disable hook scripts for this notebook. Returns the names changed."""
        vault = self.vault
        data = hooks_trust()
        key = str(vault.root.resolve())
        cur = data.get(key, {})
        changed = []
        for ev, f in self.hook_scripts():
            if names and f.name not in names:
                continue
            if enable:
                cur[f.name] = _sha(f)
            else:
                cur.pop(f.name, None)
            changed.append(f.name)
        data[key] = cur
        _hooks_trust_file().parent.mkdir(parents=True, exist_ok=True)
        _hooks_trust_file().write_text(json.dumps(data, indent=1), "utf8")
        return changed

    def run_hooks(self, event, payload, log=print):
        """Run the enabled hooks for an event. Returns [{script, ok, code, stdout, stderr}]. Never raises."""
        vault = self.vault
        scripts = self.hook_scripts(event)
        if not scripts:
            return []
        trust = hooks_trust(vault)
        cfg = vault.config()
        out = []
        for ev, f in scripts:
            if trust.get(f.name) != _sha(f):
                key = (str(f), _sha(f))
                if key not in _HOOK_WARNED:
                    _HOOK_WARNED.add(key)
                    log(f"  ⚠ hook {f.name} is not enabled{' (it changed since you enabled it)' if f.name in trust else ''} — "
                        f"run: wisewiki.py hooks enable {f.name}")
                continue
            cmd = _hook_cmd(f)
            if not cmd:
                log(f"  ⚠ hook {f.name}: don't know how to run it (use .py, .sh, .ps1, .bat, .js or make it executable)")
                continue
            body = json.dumps({"event": event, "notebook": vault.notebook or "", "vault": str(vault.root), **payload}, ensure_ascii=False, default=str)
            t0 = time.time()
            try:
                r = subprocess.run(cmd, input=body, capture_output=True, text=True, cwd=vault.root, timeout=int(cfg.get("hook_timeout") or 60),
                                   env={**os.environ, **{f"{pre}_{k}": v_ for pre in ("WISEWIKI", "LLMWIKI")      # LLMWIKI_*: scripts written before v0.22
                                                         for k, v_ in (("EVENT", event), ("VAULT", str(vault.root)), ("NOTEBOOK", vault.notebook or ""))}})
                res = {"script": f.name, "ok": r.returncode == 0, "code": r.returncode, "stdout": r.stdout[-20000:], "stderr": r.stderr[-4000:]}
            except subprocess.TimeoutExpired:
                res = {"script": f.name, "ok": False, "code": None, "stdout": "", "stderr": f"timed out after {cfg.get('hook_timeout') or 60}s"}
            except OSError as e:
                res = {"script": f.name, "ok": False, "code": None, "stdout": "", "stderr": str(e)}
            out.append(res)
            log(f"  ⚙ hook {f.name}: " + ("ok" if res["ok"] else f"failed — {(res['stderr'] or '').strip().splitlines()[-1:] or ['exit ' + str(res['code'])]}"[:200]))
            try:
                with open(vault.root / ".wisewiki" / "hooks.log", "a", encoding="utf8") as lf:
                    lf.write(json.dumps({"at": stamp(), "event": event, "script": f.name, "ok": res["ok"], "code": res["code"],
                                         "ms": int((time.time() - t0) * 1000), "stderr": res["stderr"][-500:]}) + "\n")
            except OSError:
                pass
        return out

    def _post_hook(self, event, result, log):
        vault = self.vault
        try:
            self.run_hooks(event, {"result": result}, log)
        except Exception as e:                      # a hook must never break the work it reports on
            log(f"  ⚠ hook error: {e}")


# ── function API: each call builds the service and runs the method ──

def hook_scripts(vault, *args, **kwargs):
    """See Hooks.hook_scripts. (Same as Hooks(vault).hook_scripts.)"""
    return Hooks(vault).hook_scripts(*args, **kwargs)


def hooks_status(vault, *args, **kwargs):
    """See Hooks.hooks_status. (Same as Hooks(vault).hooks_status.)"""
    return Hooks(vault).hooks_status(*args, **kwargs)


def hooks_set(vault, *args, **kwargs):
    """Enable (record the fingerprint of) or disable hook scripts for this notebook. Returns the names changed. (Same as Hooks(vault).hooks_set.)"""
    return Hooks(vault).hooks_set(*args, **kwargs)


def run_hooks(vault, *args, **kwargs):
    """Run the enabled hooks for an event. Returns [{script, ok, code, stdout, stderr}]. Never raises. (Same as Hooks(vault).run_hooks.)"""
    return Hooks(vault).run_hooks(*args, **kwargs)


def _post_hook(vault, *args, **kwargs):
    """See Hooks._post_hook. (Same as Hooks(vault)._post_hook.)"""
    return Hooks(vault)._post_hook(*args, **kwargs)
