"""wisewiki.util: Small text, date, frontmatter and wikilink helpers."""

import datetime as dt
import hashlib
import json
import re
from html import unescape
from pathlib import Path

from .config import STOP, WIKILINK_RE


# ───────────────────────────── utilities ─────────────────────────────

def today():
    return dt.date.today().isoformat()


def stamp():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def clean_title(t):
    t = re.sub(r'[\\/:*?"<>|#^\[\]\n\r\t]', " ", str(t or ""))
    t = re.sub(r"\s+", " ", t).strip(" .")
    return t[:100] or "Untitled"


def parse_frontmatter(text):
    if not text.startswith("---"):
        return {}, text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" not in line or line.startswith((" ", "-")):
            continue
        k, v = line.split(":", 1)
        v = v.strip()
        if v.startswith("[") and v.endswith("]"):
            try:
                v = json.loads(v)
            except Exception:
                v = [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
        elif len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            try:
                v = json.loads(v) if v[0] == '"' else v[1:-1]
            except Exception:
                v = v[1:-1]
        meta[k.strip()] = v
    return meta, text[m.end():]


def dump_frontmatter(meta):
    lines = ["---"]
    for k, v in meta.items():
        if v is None or v == "":
            continue
        if isinstance(v, (list, tuple)):
            lines.append(f"{k}: {json.dumps(list(v), ensure_ascii=False)}")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        elif k in ("summary", "title", "raw", "question") or re.search(r"[:#\[\]{}\"']", str(v)):
            lines.append(f"{k}: {json.dumps(str(v), ensure_ascii=False)}")
        else:
            lines.append(f"{k}: {v}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def links_in(text):
    """Local wikilink targets. Cross-notebook links ([[nb:slug/Title]]) are left out — see nb_links()."""
    return [x for x in (m.group(1).strip() for m in WIKILINK_RE.finditer(text)) if not x.startswith("nb:")]


def nb_links(text):
    return [m.group(1).strip() for m in WIKILINK_RE.finditer(text) if m.group(1).strip().startswith("nb:")]


def resolve_ref(vault, ref):
    """'Title' or 'nb:slug/Title' → (vault, path) or (None, None)."""
    ref = str(ref).strip()
    if ref.startswith("nb:"):
        slug, _, title = ref[3:].partition("/")
        lib = getattr(vault, "library", None)
        if not lib or not title:
            return None, None
        try:
            v = lib.vault(slug)
        except ValueError:
            return None, None
        p = v.find(title)
        return (v, p) if p else (None, None)
    p = vault.find(ref)
    return (vault, p) if p else (None, None)


def tokens(text):
    return [w for w in re.findall(r"[a-z0-9][a-z0-9\-']{2,}", text.lower()) if w not in STOP]


def html_to_text(s):
    s = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", s)
    pres = []
    s = re.sub(r"(?is)<pre[^>]*>(.*?)</pre>", lambda m: f"\n\x00PRE{pres.append(unescape(re.sub(r'<[^>]+>', '', m.group(1)))) or len(pres) - 1}\x00\n", s)
    s = re.sub(r"(?is)<a\b[^>]*href=[\"'](https?://[^\"']+)[\"'][^>]*>(.*?)</a>", r"[\2](\1)", s)
    s = re.sub(r"(?i)</t[dh]>", " | ", s)
    s = re.sub(r"(?i)</tr>", "\n", s)
    s = re.sub(r"(?i)<(b|strong)\b[^>]*>(.*?)</\1>", r"**\2**", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</li>", "\n", s)
    s = re.sub(r"(?i)<h(\d)[^>]*>", lambda m: "\n" + "#" * int(m.group(1)) + " ", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n- ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = unescape(s)
    s = re.sub(r"[ \t]+", " ", s)
    s = "\n".join(l.strip() for l in s.splitlines())
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return re.sub(r"\x00PRE(\d+)\x00", lambda m: "```\n" + pres[int(m.group(1))].strip("\n") + "\n```", s)


def extract_json(text):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.M)
    start = t.find("{")
    end = t.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(t[start:end + 1])


def clean_body(text, title):
    t = re.sub(r"(?s)<think>.*?</think>", "", text).strip()
    fence = re.match(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", t, re.S)
    if fence:
        t = fence.group(1).strip()
    _, t = parse_frontmatter(t)
    t = t.strip()
    lines = t.splitlines()
    if lines and re.match(r"^#\s+", lines[0]):
        lines[0] = f"# {title}"
    else:
        lines.insert(0, f"# {title}\n")
    return "\n".join(lines).strip()


# ───────────────────────────── citations & confidence (computed by code) ─────────────────────────────

FN_DEF = re.compile(r"^\[\^([^\]\s]+)\]:[ \t]*(.+)$", re.M)
FN_REF = re.compile(r"\[\^([^\]\s]+)\](?!:)")


# ───────────────────────────── run records: checked, undoable ingests ─────────────────────────────
# Every ingest records which pages it created or changed (with their content before), then code — not the
# model — checks the result. The record lives in <notebook>/.wisewiki/runs/<id>.json and powers "undo".

def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).exists() else None


def _slug(s, n=80):
    s = re.sub(r"[^\w\s-]", "", str(s)).strip().lower()
    return re.sub(r"[\s_-]+", "-", s)[:n].strip("-") or "page"
_STOP_WORDS = set("the a an and or of in on for to with by from what how why is are was were does do vs versus about into "
                  "at as its it this that their".split())


def _topic_terms(topic):
    return {w[:5] for w in re.findall(r"[a-z0-9]+", topic.lower()) if len(w) > 2 and w not in _STOP_WORDS}


class VaultService:
    """Base for the operations on one vault (ingest, query, lint…). Each service is a small object that holds the
    vault; get one from the vault, e.g. vault.ingestor.ingest(paths) or vault.linter.lint(fix=True)."""

    def __init__(self, vault):
        self.vault = vault

    def config(self):
        return self.vault.config()

    def __repr__(self):
        return f"<{type(self).__name__} {self.vault.root}>"
