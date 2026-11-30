"""wisewiki.inbox: The inbox/ drop folder."""

import os
import re
import shutil
import time
from pathlib import Path

from .config import REV_DIR, SOURCE_EXT
from .util import _sha, today
from .llm import LLMError
from .web import RAW_WRITE_LOCK
from .ingestion import ingest
from .util import VaultService


# ───────────────────────────── inbox ─────────────────────────────
# Drop files into <notebook>/inbox/. They get clean names, move into raw/inbox/<date>/ (or inbox/_duplicates/ and
# inbox/_unsupported/), and are ingested. .url shortcut files are fetched as web pages.

INBOX_SKIP = {".ds_store", "thumbs.db", "desktop.ini"}


def _inbox_files(root, settle=0.0):
    box = Path(root) / "inbox"
    if not box.is_dir():
        return
    now = time.time()
    for f in sorted(box.rglob("*")):
        rel = f.relative_to(box).parts
        if not f.is_file() or f.name.lower() in INBOX_SKIP or any(x.startswith((".", "_")) for x in rel) or f.name.endswith((".part", ".crdownload", ".tmp")):
            continue
        try:
            if settle and now - f.stat().st_mtime < settle:   # still being copied in
                continue
        except OSError:
            continue
        yield f


def clean_filename(name):
    """'Résumé (Final) v2!!.PDF' → 'resume-final-v2.pdf'."""
    import unicodedata
    stem, ext = os.path.splitext(name)
    stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")[:80] or "file"
    return stem + re.sub(r"[^a-z0-9.]", "", ext.lower())


class Inbox(VaultService):
    """The inbox/ drop folder: tidy, de-duplicate and add what lands there.

    Get one with vault.inbox; the module-level functions below do the same for code written before the package."""

    def process_inbox(self, log=print, settle=2.0):
        """Move what is in inbox/ into raw/ (checked: duplicates and unsupported files set aside). Returns what moved."""
        vault = self.vault
        box = vault.root / "inbox"
        box.mkdir(parents=True, exist_ok=True)
        have = {}
        for f in (vault.raw.rglob("*") if vault.raw.exists() else []):
            if f.is_file() and REV_DIR not in f.relative_to(vault.raw).parts[:1]:
                have.setdefault(f.stat().st_size, []).append(f)
        out = {"moved": [], "duplicates": [], "unsupported": [], "urls": []}
        day = vault.raw / "inbox" / today()

        def aside(f, sub):
            d = box / sub
            d.mkdir(exist_ok=True)
            dest = d / f.name
            n = 1
            while dest.exists():
                dest = d / f"{f.stem}-{n}{f.suffix}"; n += 1
            shutil.move(str(f), dest)
            return dest
        for f in list(_inbox_files(vault.root, settle)):
            rel = f.relative_to(box).as_posix()
            ext = f.suffix.lower()
            if ext in (".url", ".webloc"):
                txt = f.read_text("utf8", errors="replace")
                m = re.search(r"(?im)^URL=(\S+)", txt) or re.search(r"<string>(https?://[^<]+)</string>", txt)
                if m:
                    out["urls"].append(m.group(1).strip())
                    aside(f, "_done")
                    continue
            if ext not in SOURCE_EXT:
                out["unsupported"].append({"file": rel, "kept": aside(f, "_unsupported").relative_to(vault.root).as_posix()})
                continue
            sha = _sha(f)
            dup = next((x for x in have.get(f.stat().st_size, []) if _sha(x) == sha), None)
            if dup:
                out["duplicates"].append({"file": rel, "same_as": dup.relative_to(vault.root).as_posix(),
                                          "kept": aside(f, "_duplicates").relative_to(vault.root).as_posix()})
                continue
            with RAW_WRITE_LOCK:
                day.mkdir(parents=True, exist_ok=True)
                name = clean_filename(f.name)
                dest = day / name
                n = 2
                while dest.exists():
                    dest = day / f"{Path(name).stem}-{n}{Path(name).suffix}"; n += 1
                shutil.move(str(f), dest)
            have.setdefault(dest.stat().st_size, []).append(dest)
            out["moved"].append({"from": rel, "to": dest.relative_to(vault.root).as_posix()})
        for m in out["moved"]:
            log(f"  📥 {m['from']} → {m['to']}")
        for d in out["duplicates"]:
            log(f"  ↻ {d['file']} is already in raw/ ({d['same_as']}) — set aside in inbox/_duplicates/")
        for u in out["unsupported"]:
            log(f"  – {u['file']}: not a readable file type — set aside in inbox/_unsupported/")
        if any(out.values()):
            vault.log("inbox", f"{len(out['moved'])} file(s) moved to raw/",
                      "".join(f"- `{m['from']}` → `{m['to']}`\n" for m in out["moved"]) +
                      "".join(f"- duplicate: `{d['file']}`\n" for d in out["duplicates"]) + "".join(f"- url: {u}\n" for u in out["urls"]))
        return out

    def inbox_and_ingest(self, log=print, topic=None, settle=2.0):
        """Process the inbox, then ingest each new file (and .url link) as its own checked run."""
        vault = self.vault
        box = self.process_inbox(log, settle)
        results = []
        for x in [vault.root / m["to"] for m in box["moved"]] + box["urls"]:
            try:
                results.append(ingest(vault, x if isinstance(x, str) else x, log, topic))
            except (SystemExit, LLMError) as e:
                log(f"✗ {x}: {e}")
                results.append({"failed": str(x if isinstance(x, str) else x.relative_to(vault.root).as_posix()), "error": str(e)})
        return {"sources": results, "inbox": box}


# ── function API: each call builds the service and runs the method ──

def process_inbox(vault, *args, **kwargs):
    """Move what is in inbox/ into raw/ (checked: duplicates and unsupported files set aside). Returns what moved. (Same as Inbox(vault).process_inbox.)"""
    return Inbox(vault).process_inbox(*args, **kwargs)


def inbox_and_ingest(vault, *args, **kwargs):
    """Process the inbox, then ingest each new file (and .url link) as its own checked run. (Same as Inbox(vault).inbox_and_ingest.)"""
    return Inbox(vault).inbox_and_ingest(*args, **kwargs)
