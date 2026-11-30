"""wisewiki.importer: Bulk import from Git, sitemaps and the Wayback Machine."""

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from html import unescape
from pathlib import Path
from urllib.parse import urlencode

from .config import REV_DIR, SOURCE_EXT
from .util import _sha, _slug, clean_title, dump_frontmatter, parse_frontmatter, stamp
from .revisions import _content_key, keep_revision
from .web import _raw_state, _save_hit
from .util import VaultService


# ───────────────────────────── bulk import ─────────────────────────────
# Many sources at once — a Git repo (or folder) of docs, a site's sitemap, or a page's history in the Wayback Machine.
# Like research, an import only SAVES into raw/ (checked before/after); you decide what to ingest.


def _git_files(src, rev, sub, globs, log):
    """(repo_name, commit, root dir, [(relpath, blob)]) for a git URL or a local folder."""
    import fnmatch
    import tempfile
    is_url = bool(re.match(r"^(https?|git|ssh)://|^git@", src))
    tmp = None
    if is_url:
        if not shutil.which("git"):
            raise ValueError("importing a Git repository needs git installed")
        tmp = tempfile.mkdtemp(prefix="wisewiki-git-")
        cmd = ["git", "clone", "--depth", "1", "--quiet"] + (["--branch", rev] if rev else []) + [src, tmp]
        log(f"  cloning {src}" + (f" @ {rev}" if rev else ""))
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode:
            shutil.rmtree(tmp, ignore_errors=True)
            raise ValueError(f"git clone failed: {r.stderr.strip()[-300:]}")
        root = Path(tmp)
    else:
        root = Path(src).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"no folder {src}")
    name = re.sub(r"\.git$", "", (src.rstrip("/").rsplit("/", 1)[-1] if is_url else root.name)) or "repo"
    commit, blobs = "", {}
    if (root / ".git").exists() and shutil.which("git"):
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
        commit = r.stdout.strip()
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-s"], capture_output=True, text=True)
        for line in r.stdout.splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4:
                blobs[parts[3]] = parts[1]
    files = []
    for f in sorted(root.rglob("*")):
        rel = f.relative_to(root).as_posix()
        if not f.is_file() or any(x.startswith(".") for x in rel.split("/")) or (sub and not rel.startswith(sub.strip("/") + "/")):
            continue
        if f.suffix.lower() not in SOURCE_EXT or (globs and not any(fnmatch.fnmatch(f.name, g) for g in globs)):
            continue
        files.append((rel, blobs.get(rel, "")))
    return name, commit, root, files, tmp


class Importer(VaultService):
    """Bulk import from a Git repo, a sitemap or the Wayback Machine.

    Get one with vault.importer; the module-level functions below do the same for code written before the package."""

    def _import_checks(self, before, wiki_before, reported, updated=()):
        vault = self.vault
        after = _raw_state(vault)
        new = {k for k in after if k not in before}
        changed = {k for k in before if k in after and before[k] != after[k]}
        revs = {k for k in new if k.split("/")[1:2] == [REV_DIR]}
        wiki_after = {pg["path"].name: _sha(pg["path"]) for pg in vault.page_meta_all()}
        return [
            {"check": "every reported source is on disk", "ok": all(after.get(k, (0,))[0] > 0 for k in reported), "level": "error",
             "detail": f"{len(reported)} file(s)"},
            {"check": "nothing unreported appeared in raw/", "ok": not (new - set(reported) - revs), "level": "error",
             "detail": ", ".join(sorted(new - set(reported) - revs)[:5])},
            {"check": "only updated sources changed, each with its old version kept", "ok": changed <= set(updated) and len(revs) >= len(set(updated)),
             "level": "error", "detail": ", ".join(sorted(changed - set(updated))[:5]) or f"{len(updated)} updated"},
            {"check": "wiki pages untouched (an import never writes pages)", "ok": wiki_after == wiki_before, "level": "error", "detail": ""},
        ]

    def _sitemap_urls(self, url, match, limit, log):
        """URLs listed in a sitemap (following a sitemap index one level), filtered by a regex."""
        vault = self.vault
        base = url.rstrip("/")
        cands = [url] if url.endswith(".xml") or "sitemap" in url.lower() else [base + "/sitemap.xml", base + "/sitemap_index.xml"]
        rx = re.compile(match) if match else None
        out, seen_maps = [], set()

        def get(u):
            req = urllib.request.Request(u, headers={"User-Agent": "wisewiki/1.0 (personal knowledge base)"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            if u.endswith(".gz") or data[:2] == b"\x1f\x8b":
                import gzip
                data = gzip.decompress(data)
            return data.decode("utf8", errors="replace")
        queue = list(cands)
        while queue and len(seen_maps) < 25:
            u = queue.pop(0)
            if u in seen_maps:
                continue
            seen_maps.add(u)
            try:
                xml = get(u)
            except Exception as e:
                log(f"  could not read {u}: {e}")
                continue
            locs = [unescape(x.strip()) for x in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml)]
            if locs and u in cands:                               # found the site's sitemap: stop guessing other names
                queue = [x for x in queue if x not in cands]
            if "<sitemapindex" in xml:
                queue += [x for x in locs if x not in seen_maps]
                continue
            for x in locs:
                if (not rx or rx.search(x)) and x not in out:
                    out.append(x)
        log(f"  sitemap: {len(out)} matching page(s)" + (f", taking {min(limit, len(out))}" if len(out) > limit else ""))
        return out[:limit]

    def _wayback_snapshots(self, url, frm, to, limit, log):
        """Distinct archived versions of a page from the Wayback Machine CDX API, spread over the period."""
        vault = self.vault
        cfg = vault.config()
        base = str(cfg.get("wayback_url") or "https://web.archive.org").rstrip("/")
        q = {"url": url, "output": "json", "fl": "timestamp,original,statuscode,digest", "filter": "statuscode:200", "collapse": "digest"}
        if frm:
            q["from"] = str(frm)
        if to:
            q["to"] = str(to)
        req = urllib.request.Request(f"{base}/cdx/search/cdx?" + urlencode(q), headers={"User-Agent": "wisewiki/1.0 (personal knowledge base)"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                rows = json.loads(r.read().decode("utf8") or "[]")
        except Exception as e:
            raise ValueError(f"the Wayback Machine did not answer: {e}")
        rows = [dict(zip(rows[0], x)) for x in rows[1:]] if rows else []
        log(f"  Wayback Machine: {len(rows)} distinct version(s)")
        if len(rows) > limit:                                     # spread evenly over time, always keeping first and last
            step = (len(rows) - 1) / (limit - 1) if limit > 1 else 0
            rows = [rows[round(i * step)] for i in range(limit)] if limit > 1 else rows[-1:]
        return [{"ts": x["timestamp"], "original": x["original"], "url": f"{base}/web/{x['timestamp']}id_/{x['original']}"} for x in rows]

    def import_sources(self, kind, target, path=None, glob=None, rev=None, match=None, limit=None, frm=None, to=None,
                       topic=None, log=print):
        """Bulk import into raw/: kind = git (URL or local folder) | sitemap (URL) | wayback (URL). Never writes pages."""
        vault = self.vault
        cfg = vault.config()
        limit = int(limit or cfg.get("import_max_files") or 200)
        target = str(target or "").strip()
        if not target:
            raise ValueError("import what? e.g. /import git https://github.com/org/docs --path docs")
        rid = "import-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex()
        before = _raw_state(vault)
        wiki_before = {pg["path"].name: _sha(pg["path"]) for pg in vault.page_meta_all()}
        saved, have, skipped, failed, updated = [], [], [], [], []
        log(f"▶ import ({kind}): {target}")
        if kind == "git":
            globs = [g.strip() for g in (glob or "").split(",") if g.strip()]
            name, commit, root, files, tmp = _git_files(target, rev, path, globs, log)
            try:
                if len(files) > limit:
                    skipped += [{"title": r_, "url": "", "why": f"over the limit of {limit} files"} for r_, _ in files[limit:]]
                    files = files[:limit]
                dest_root = vault.raw / "git" / _slug(name, 60)
                for rel, blob in files:
                    srcf = root / rel
                    dest = dest_root / rel
                    prov = {"source_repo": target if re.match(r"^(https?|git|ssh)://|^git@", target) else str(root),
                            "source_path": rel, "source_commit": commit, "source_blob": blob, "import_run": rid,
                            **({"topic": clean_title(topic)} if topic else {})}
                    if srcf.suffix.lower() in (".md", ".markdown", ".txt"):
                        m_, b_ = parse_frontmatter(srcf.read_text("utf8", errors="replace"))
                        title = m_.get("title") or next((l.lstrip("# ").strip() for l in b_.splitlines() if l.startswith("# ")), "") or srcf.stem
                        content = dump_frontmatter({**m_, "title": title, **prov}) + "\n" + b_.lstrip("\n")
                        rec = {"title": title, "url": f"{target}#{rel}", "path": dest.relative_to(vault.root).as_posix(), "chars": len(b_)}
                        if dest.exists():
                            if _content_key(dest.read_text("utf8", errors="replace")) == _content_key(content):
                                have.append(rec); continue
                            keep_revision(vault, dest)
                            updated.append(rec["path"])
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(content, "utf8")
                    else:
                        rec = {"title": srcf.name, "url": f"{target}#{rel}", "path": dest.relative_to(vault.root).as_posix(), "chars": srcf.stat().st_size}
                        if dest.exists():
                            if _sha(dest) == _sha(srcf):
                                have.append(rec); continue
                            keep_revision(vault, dest)
                            updated.append(rec["path"])
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(srcf, dest)
                    saved.append(rec)
                log(f"  {len(saved)} file(s) saved ({len(updated)} updated), {len(have)} unchanged" + (f" · commit {commit[:10]}" if commit else ""))
                manifest = {"run": rid, "kind": "git", "source": target, "commit": commit, "path": path or "", "files": [s["path"] for s in saved + have]}
            finally:
                if tmp:
                    shutil.rmtree(tmp, ignore_errors=True)
        elif kind in ("sitemap", "wayback"):
            if kind == "sitemap":
                urls = [{"url": u, "title": u, "meta": {}} for u in self._sitemap_urls(target, match, limit, log)]
            else:
                urls = [{"url": s["url"], "title": f"{s['original']} @ {s['ts'][:8]}",
                         "meta": {"archived_from": s["original"], "archived_at": f"{s['ts'][:4]}-{s['ts'][4:6]}-{s['ts'][6:8]}"}}
                        for s in self._wayback_snapshots(target, frm, to, min(limit, 50), log)]
            from concurrent.futures import ThreadPoolExecutor

            def one(u):
                h = {"title": u["title"], "url": u["url"], "snippet": "", "rank": 0}
                return _save_hit(vault, cfg, h, {"import_run": rid, "import_kind": kind, **u["meta"]}, topic)
            buckets = {"saved": saved, "have": have, "skipped": skipped, "failed": failed}
            with ThreadPoolExecutor(max_workers=max(1, min(4, int(cfg.get("deep_workers") or 4)))) as ex:
                for status, rec in ex.map(one, urls):
                    buckets[status].append(rec)
                    if status == "saved":
                        log(f"    ✓ {rec['title'][:90]}")
            manifest = {"run": rid, "kind": kind, "source": target, "match": match or "", "from": frm or "", "to": to or "",
                        "files": [s["path"] for s in saved]}
        else:
            raise ValueError("import kind must be git, sitemap or wayback")
        checks = self._import_checks(before, wiki_before, [s["path"] for s in saved], updated)
        d = vault.root / ".wisewiki" / "imports"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{rid}.json").write_text(json.dumps({**manifest, "at": stamp(), "checks": checks}, ensure_ascii=False, indent=1), "utf8")
        vault.log("import", f"{kind}: {target}", f"- {len(saved)} source(s) saved to raw/ ({len(updated)} updated, old versions kept), "
                  f"{len(have)} unchanged, {len(skipped)} skipped, {len(failed)} failed — not added to the wiki yet\n- run: `{rid}`")
        ok = all(c["ok"] for c in checks if c["level"] == "error")
        log(f"{'✓' if ok else '✗'} import: {len(saved)} source(s) saved — nothing was added to the wiki yet")
        return {"run": rid, "import": kind, "query": target, "topic": topic or "", "ok": ok, "saved": saved, "have": have,
                "skipped": skipped, "failed": failed, "updated": updated, "checks": checks, "usage": "no model used"}


# ── function API: each call builds the service and runs the method ──

def _import_checks(vault, *args, **kwargs):
    """See Importer._import_checks. (Same as Importer(vault)._import_checks.)"""
    return Importer(vault)._import_checks(*args, **kwargs)


def _sitemap_urls(vault, *args, **kwargs):
    """URLs listed in a sitemap (following a sitemap index one level), filtered by a regex. (Same as Importer(vault)._sitemap_urls.)"""
    return Importer(vault)._sitemap_urls(*args, **kwargs)


def _wayback_snapshots(vault, *args, **kwargs):
    """Distinct archived versions of a page from the Wayback Machine CDX API, spread over the period. (Same as Importer(vault)._wayback_snapshots.)"""
    return Importer(vault)._wayback_snapshots(*args, **kwargs)


def import_sources(vault, *args, **kwargs):
    """Bulk import into raw/: kind = git (URL or local folder) | sitemap (URL) | wayback (URL). Never writes pages. (Same as Importer(vault).import_sources.)"""
    return Importer(vault).import_sources(*args, **kwargs)
