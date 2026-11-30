"""wisewiki.web: Fetching web pages, snapshots, clipping and refreshing sources."""

import re
import threading
import urllib.error
import urllib.request
from html import unescape
from pathlib import Path
from urllib.parse import urlparse

from .util import _sha, _slug, clean_title, dump_frontmatter, html_to_text, parse_frontmatter, stamp
from .revisions import _content_key, _set_fm, keep_revision
from .util import VaultService


def extract_main_html(html):
    """Pick the main readable part of a page (article > main > body) and drop chrome."""
    html = re.sub(r"(?is)<(script|style|noscript|svg|iframe|form|button|template)\b.*?</\1>", " ", html)
    html = re.sub(r"(?is)<!--.*?-->", " ", html)
    for tag in ("article", "main"):
        blocks = re.findall(rf"(?is)<{tag}\b[^>]*>(.*?)</{tag}>", html)
        if blocks:
            best = max(blocks, key=len)
            if len(re.sub(r"<[^>]+>", "", best)) > 500:
                html = best
                break
    else:
        m = re.search(r"(?is)<body\b[^>]*>(.*)</body>", html)
        html = m.group(1) if m else html
    return re.sub(r"(?is)<(nav|header|footer|aside)\b.*?</\1>", " ", html)


TRACKING_PARAMS = re.compile(r"^(utm_[a-z]+|fbclid|gclid|mc_cid|mc_eid|ref_src|igshid)$", re.I)


def norm_url(url):
    """Canonical form for "is this the same page?": lower-case host, no fragment, no tracking
    parameters, no trailing slash. Used only for matching; the snapshot keeps the URL as given."""
    try:
        u = urlparse(str(url or "").strip())
    except ValueError:
        return ""
    if u.scheme not in ("http", "https") or not u.hostname:
        return ""
    host = u.hostname.lower().removeprefix("www.")
    port = f":{u.port}" if u.port and u.port not in (80, 443) else ""
    q = "&".join(sorted(kv for kv in u.query.split("&") if kv and not TRACKING_PARAMS.match(kv.split("=")[0])))
    path = u.path.rstrip("/") or "/"
    return f"{host}{port}{path}" + (f"?{q}" if q else "")


RAW_WRITE_LOCK = threading.Lock()


def _domain_in(host, domains):
    if isinstance(domains, str):
        domains = re.split(r"[\s,]+", domains)
    host = (host or "").lower().removeprefix("www.")
    return any(host == d or host.endswith("." + d) for d in (str(x).lower().removeprefix("www.").strip() for x in domains or []) if d)


class WebSources(VaultService):
    """Web pages as sources: fetching, snapshots, clipping and refreshing.

    Get one with vault.web; the module-level functions below do the same for code written before the package."""

    def refresh_source(self, raw, log=print):
        """Fetch a web source again. Unchanged: nothing happens. Changed: the old version goes to raw/_revisions/ and the
        new one takes its place (same path, so re-ingesting updates the same pages). Returns what happened."""
        vault = self.vault
        import difflib
        f = vault.root / raw if not Path(raw).is_absolute() else Path(raw)
        if not f.is_file():
            raise ValueError(f"no file {raw}")
        meta, _ = parse_frontmatter(f.read_text("utf8", errors="replace")[:4000]) if f.suffix == ".md" else ({}, "")
        url = meta.get("source_url") or meta.get("requested_url")
        if not url:
            raise ValueError("this source has no web address to check (only clipped or fetched pages can be refreshed)")
        tmp = self.fetch_url(url, log=log, fresh=True, subdir="_incoming")
        try:
            old_text = f.read_text("utf8", errors="replace")
            new_text = tmp.read_text("utf8", errors="replace") if tmp.suffix == ".md" else ""
            if tmp.suffix != f.suffix:
                raise ValueError("the page changed type (e.g. HTML became PDF) — add it as a new source instead")
            same = _content_key(old_text) == _content_key(new_text) if f.suffix == ".md" else _sha(tmp) == _sha(f)
            rel = f.relative_to(vault.root).as_posix()
            if same:
                log(f"  unchanged since {meta.get('updated') or meta.get('fetched') or meta.get('clipped') or 'it was saved'}")
                _set_fm(f, {"checked": stamp()})
                return {"path": rel, "status": "unchanged", "url": url}
            a, b = parse_frontmatter(old_text)[1].splitlines(), parse_frontmatter(new_text)[1].splitlines()
            sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
            added = sum(j2 - j1 for op, i1, i2, j1, j2 in sm.get_opcodes() if op in ("insert", "replace"))
            removed = sum(i2 - i1 for op, i1, i2, j1, j2 in sm.get_opcodes() if op in ("delete", "replace"))
            with RAW_WRITE_LOCK:
                rev = keep_revision(vault, f)
                nmeta, nbody = parse_frontmatter(new_text)
                keep = {k: meta[k] for k in ("topic", "tags", "private", "clipped", "fetched") if meta.get(k)}
                nmeta.update(keep)
                nmeta.update({"updated": stamp(), "revision": int(meta.get("revision") or 1) + 1, "supersedes": rev})
                f.write_text(dump_frontmatter(nmeta) + "\n" + nbody.strip() + "\n", "utf8")
            vault.log("refresh", rel, f"- changed upstream: +{added} / −{removed} lines\n- previous version: `{rev}`")
            log(f"  changed: +{added} / −{removed} lines · previous version kept as {rev}")
            return {"path": rel, "status": "changed", "url": url, "added": added, "removed": removed, "revision": rev,
                    "similarity": round(sm.ratio(), 3)}
        finally:
            if tmp.exists():
                tmp.unlink()
            try:
                tmp.parent.rmdir()
            except OSError:
                pass

    def find_snapshot(self, url):
        """The raw/web snapshot of this URL in THIS notebook, if any. Each notebook keeps its own."""
        vault = self.vault
        key = norm_url(url)
        web = vault.raw / "web"
        if not key or not web.exists():
            return None
        for f in sorted(web.glob("*.md")):
            meta, _ = parse_frontmatter(f.read_text("utf8", errors="replace")[:3000])
            if key in (norm_url(meta.get("source_url")), norm_url(meta.get("requested_url"))):
                return f
        return None

    def fetch_url(self, url, topic=None, log=print, extra_meta=None, fresh=False, subdir="web"):
        """Download a web page (or PDF) into raw/web/ as an immutable local snapshot."""
        vault = self.vault
        web = vault.raw / subdir
        web.mkdir(parents=True, exist_ok=True)
        f = None if fresh else self.find_snapshot(url)
        if f:
            log(f"  {url} is already saved as {f.relative_to(vault.root).as_posix()} — re-using that snapshot")
            return f
        log(f"  fetching {url}")
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) wisewiki/1.0 (personal knowledge base)",
            "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,text/plain;q=0.8,*/*;q=0.5"})
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                charset = r.headers.get_content_charset() or "utf-8"
                final = r.geturl()
                data = r.read(30_000_000)
        except urllib.error.HTTPError as e:
            raise SystemExit(f"could not fetch {url}: HTTP {e.code}")
        except Exception as e:
            raise SystemExit(f"could not fetch {url}: {e}")
        host = urlparse(final).hostname or "web"
        base = _slug(Path(urlparse(final).path).stem or host)
        if "pdf" in ctype or final.lower().endswith(".pdf") or data[:5] == b"%PDF-":
            with RAW_WRITE_LOCK:
                dest = web / f"{host}-{base}.pdf"
                n = 1
                while dest.exists():
                    dest = web / f"{host}-{base}-{n}.pdf"; n += 1
                dest.write_bytes(data)
            log(f"  saved PDF → {dest.relative_to(vault.root).as_posix()}")
            return dest
        raw_html = data.decode(charset, errors="replace")
        if "html" in ctype or re.search(r"(?i)<html|<body|<p\b", raw_html[:5000]):
            m = (re.search(r'(?is)<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', raw_html)
                 or re.search(r"(?is)<title[^>]*>(.*?)</title>", raw_html))
            title = re.sub(r"\s+", " ", unescape(m.group(1))).strip() if m else host
            text = html_to_text(extract_main_html(raw_html))
        else:
            title, text = Path(urlparse(final).path).name or host, raw_html
        if len(text) < 300:
            log("  ⚠ very little text found — the page may need JavaScript or a login. "
                "Save it from your browser (File → Save As / print to PDF) and ingest the file instead.")
        meta = {"title": title, "source_url": final, "requested_url": url if url != final else "",
                "fetched": stamp(), "topic": clean_title(topic) if topic else "", **(extra_meta or {})}
        with RAW_WRITE_LOCK:
            dest = web / f"{_slug(title, 70)}.md"
            n = 1
            while dest.exists():
                dest = web / f"{_slug(title, 70)}-{n}.md"; n += 1
            dest.write_text(dump_frontmatter(meta) + f"\n# {title}\n\nSource: <{final}>  \nCaptured: {stamp()}\n\n{text}\n", "utf8")
        log(f"  saved page snapshot → {dest.relative_to(vault.root).as_posix()} ({len(text):,} chars)")
        return dest

    def _prefilter_hit(self, cfg, h):
        """Why a search result is skipped before fetching (block/allow lists), or ''."""
        vault = self.vault
        host = urlparse(h["url"]).hostname or ""
        if _domain_in(host, cfg.get("research_block")):
            return f"{host} is on the block list"
        allow = cfg.get("research_allow")
        allow = [d for d in (re.split(r"[\s,]+", allow) if isinstance(allow, str) else allow or []) if d]
        if allow and not _domain_in(host, allow):
            return f"{host} is not on the allow list"
        return ""

    def _save_hit(self, cfg, h, provenance, topic=None):
        """Fetch one result into raw/web/ unless already there. Returns (saved|have|skipped|failed, record)."""
        vault = self.vault
        old = self.find_snapshot(h["url"])
        if old:
            return "have", {**h, "path": old.relative_to(vault.root).as_posix()}
        try:
            f = self.fetch_url(h["url"], topic, log=lambda *a: None, extra_meta=provenance)
        except (SystemExit, Exception) as e:
            return "failed", {**h, "why": str(e).replace(f"could not fetch {h['url']}: ", "")}
        rel = f.relative_to(vault.root).as_posix()
        chars = f.stat().st_size if f.suffix == ".pdf" else len(parse_frontmatter(f.read_text("utf8", errors="replace"))[1])
        min_chars = int(cfg.get("research_min_chars") or 0)
        if f.suffix == ".md" and chars < min_chars:
            f.unlink()
            return "skipped", {**h, "why": f"too thin ({chars} characters of text, minimum {min_chars})"}
        return "saved", {**h, "path": rel, "chars": chars}

    def _raw_state(self):
        vault = self.vault
        if not vault.raw.exists():
            return {}
        return {f.relative_to(vault.root).as_posix(): (f.stat().st_size, _sha(f)) for f in vault.raw.rglob("*") if f.is_file()}

    def save_clip(self, d):
        """Save a clip from the browser clipper (rendered page → markdown) into raw/web/.

        Clipping a URL this notebook already has updates that snapshot in place (same file, so the
        same source page is re-compiled) instead of adding a second copy. Returns (path, updated)."""
        vault = self.vault
        title = re.sub(r"\s+", " ", str(d.get("title") or "Untitled clip")).strip()[:200]
        url = str(d.get("url") or "").strip()
        md = str(d.get("markdown") or "").strip()
        if not md:
            raise ValueError("nothing to save")
        web = vault.raw / "web"
        web.mkdir(parents=True, exist_ok=True)
        meta = {"title": title, "source_url": url, "clipped": stamp(), "topic": clean_title(d["topic"]) if d.get("topic") else "",
                "author": str(d.get("author") or "")[:120], "published": str(d.get("published") or "")[:40],
                "description": re.sub(r"\s+", " ", str(d.get("description") or ""))[:300],
                "clip": "selection" if d.get("selection") else "page", "tags": d.get("tags") or []}
        notes = str(d.get("notes") or "").strip()
        head = f"# {title}\n\nSource: <{url}>  \nClipped: {stamp()}" + (" (selection)" if d.get("selection") else "") + "\n\n"
        if notes:
            head += "> [!note] My notes\n" + "\n".join("> " + l for l in notes.splitlines()) + "\n\n"
        old = self.find_snapshot(url) if url else None
        if old:
            prev, _ = parse_frontmatter(old.read_text("utf8", errors="replace")[:4000])
            meta["clipped"] = prev.get("clipped") or prev.get("fetched") or meta["clipped"]
            meta["updated"] = stamp()
            meta["topic"] = meta["topic"] or prev.get("topic") or ""
            meta["tags"] = list(dict.fromkeys([*(prev.get("tags") or []), *(meta["tags"] or [])]))
            for k in ("private",):
                if prev.get(k):
                    meta[k] = prev[k]
            if _content_key(old.read_text("utf8", errors="replace")) == _content_key(dump_frontmatter(meta) + "\n" + head + md):
                return old, True                                  # same content: nothing to keep
            rev = keep_revision(vault, old)
            meta["revision"] = int(prev.get("revision") or 1) + 1
            meta["supersedes"] = rev
            old.write_text(dump_frontmatter(meta) + "\n" + head + md + "\n", "utf8")
            return old, True
        dest = web / f"{_slug(title, 70)}.md"
        n = 1
        while dest.exists():
            dest = web / f"{_slug(title, 70)}-{n}.md"; n += 1
        dest.write_text(dump_frontmatter(meta) + "\n" + head + md + "\n", "utf8")
        return dest, False


# ── function API: each call builds the service and runs the method ──

def refresh_source(vault, *args, **kwargs):
    """Fetch a web source again. Unchanged: nothing happens. Changed: the old version goes to raw/_revisions/ and the (Same as WebSources(vault).refresh_source.)"""
    return WebSources(vault).refresh_source(*args, **kwargs)


def find_snapshot(vault, *args, **kwargs):
    """The raw/web snapshot of this URL in THIS notebook, if any. Each notebook keeps its own. (Same as WebSources(vault).find_snapshot.)"""
    return WebSources(vault).find_snapshot(*args, **kwargs)


def fetch_url(vault, *args, **kwargs):
    """Download a web page (or PDF) into raw/web/ as an immutable local snapshot. (Same as WebSources(vault).fetch_url.)"""
    return WebSources(vault).fetch_url(*args, **kwargs)


def _prefilter_hit(vault, *args, **kwargs):
    """Why a search result is skipped before fetching (block/allow lists), or ''. (Same as WebSources(vault)._prefilter_hit.)"""
    return WebSources(vault)._prefilter_hit(*args, **kwargs)


def _save_hit(vault, *args, **kwargs):
    """Fetch one result into raw/web/ unless already there. Returns (saved|have|skipped|failed, record). (Same as WebSources(vault)._save_hit.)"""
    return WebSources(vault)._save_hit(*args, **kwargs)


def _raw_state(vault, *args, **kwargs):
    """See WebSources._raw_state. (Same as WebSources(vault)._raw_state.)"""
    return WebSources(vault)._raw_state(*args, **kwargs)


def save_clip(vault, *args, **kwargs):
    """Save a clip from the browser clipper (rendered page → markdown) into raw/web/. (Same as WebSources(vault).save_clip.)"""
    return WebSources(vault).save_clip(*args, **kwargs)
