"""wisewiki.revisions: Earlier versions of raw sources."""

import datetime as dt
import hashlib
import re
import shutil
from pathlib import Path

from .config import REV_DIR
from .util import _sha, dump_frontmatter, parse_frontmatter
from .util import VaultService


# ───────────────────────────── source revisions ─────────────────────────────
# A source that changes upstream (a re-clip, a refresh, a newer commit) keeps its path — so its source page and the
# pages built from it stay linked — and the version it replaces is kept unchanged in raw/_revisions/.

def _content_key(text):
    """What counts as 'the same content': the body without frontmatter and capture/clip timestamps."""
    _, body = parse_frontmatter(text)
    body = re.sub(r"(?m)^(Captured|Clipped|Fetched):.*$", "", body)
    return hashlib.sha256(re.sub(r"\s+", " ", body).strip().encode()).hexdigest()


def _set_fm(f, updates):
    if f.suffix != ".md":
        return
    meta, body = parse_frontmatter(f.read_text("utf8", errors="replace"))
    meta.update(updates)
    f.write_text(dump_frontmatter(meta) + "\n" + body.lstrip("\n"), "utf8")


class Revisions(VaultService):
    """Earlier versions of raw sources, kept in raw/_revisions/.

    Get one with vault.revisions; the module-level functions below do the same for code written before the package."""

    def keep_revision(self, path):
        """Copy the current version of a raw file into raw/_revisions/. Returns its relative path."""
        vault = self.vault
        path = Path(path)
        rel = path.relative_to(vault.raw)
        d = vault.raw / REV_DIR / rel.with_suffix("")
        d.mkdir(parents=True, exist_ok=True)
        dest = d / f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{_sha(path)[:8]}{path.suffix}"
        shutil.copy2(path, dest)
        return dest.relative_to(vault.root).as_posix()

    def revisions_of(self, path):
        """Earlier versions of a raw file, newest first: [{path, at, size}]."""
        vault = self.vault
        path = Path(path) if Path(path).is_absolute() else vault.root / path
        try:
            d = vault.raw / REV_DIR / path.relative_to(vault.raw).with_suffix("")
        except ValueError:
            return []
        out = []
        for f in sorted(d.glob("*"), reverse=True) if d.is_dir() else []:
            m = re.match(r"(\d{8})-(\d{6})", f.name)
            at = f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:]} {m.group(2)[:2]}:{m.group(2)[2:4]}" if m else ""
            out.append({"path": f.relative_to(vault.root).as_posix(), "at": at, "size": f.stat().st_size})
        return out


# ── function API: each call builds the service and runs the method ──

def keep_revision(vault, *args, **kwargs):
    """Copy the current version of a raw file into raw/_revisions/. Returns its relative path. (Same as Revisions(vault).keep_revision.)"""
    return Revisions(vault).keep_revision(*args, **kwargs)


def revisions_of(vault, *args, **kwargs):
    """Earlier versions of a raw file, newest first: [{path, at, size}]. (Same as Revisions(vault).revisions_of.)"""
    return Revisions(vault).revisions_of(*args, **kwargs)
