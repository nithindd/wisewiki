"""wisewiki.readers: Readers for source files: PDF, Office, EPUB, images (OCR and descriptions)."""

import hashlib
import json
import re
import shutil
import time
from pathlib import Path

from .config import DEFAULT_CONFIG, IMAGE_EXT
from .util import html_to_text
from .llm import LLM, LLMError, providers
from .metering import Meter, cost_of, price_for


class OCRUnavailable(RuntimeError):
    pass


ZIP_MEMBER_LIMIT = 80_000_000      # refuse absurdly large members inside .docx/.pptx/.xlsx/.epub (zip bombs)


def _zip_read(z, name):
    info = z.getinfo(name)
    if info.file_size > ZIP_MEMBER_LIMIT:
        raise SystemExit(f"{name} inside the file is too large to read ({info.file_size:,} bytes)")
    return z.read(name)


def _xml(z, name):
    import xml.etree.ElementTree as ET
    return ET.fromstring(_zip_read(z, name))


def _texts(el, tag="t"):
    return "".join(x.text or "" for x in el.iter() if x.tag.rsplit("}", 1)[-1] == tag)


def _rels(z, name):
    """Relationship id -> target path for an OOXML part (e.g. ppt/slides/slide1.xml)."""
    folder, base = name.rsplit("/", 1)
    rel = f"{folder}/_rels/{base}.rels"
    if rel not in z.namelist():
        return {}
    out = {}
    for r in _xml(z, rel):
        target = r.get("Target", "")
        if not target.startswith("/"):
            parts = folder.split("/")
            for seg in target.split("/"):
                if seg == "..":
                    parts.pop()
                elif seg and seg != ".":
                    parts.append(seg)
            target = "/".join(parts)
        out[r.get("Id")] = target.lstrip("/")
    return out


R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def _blip_images(z, el, rels):
    """(bytes, ext) for every picture referenced inside an Office XML element."""
    out = []
    for b in el.iter():
        if b.tag.endswith("}blip") and b.get(R_EMBED) in rels:
            target = rels[b.get(R_EMBED)]
            try:
                out.append((_zip_read(z, target), Path(target).suffix.lower()))
            except KeyError:
                pass
    return out


def read_docx(path, desc=None):
    import zipfile
    with zipfile.ZipFile(path) as z:
        root = _xml(z, "word/document.xml")
        rels = _rels(z, "word/document.xml") if desc and desc.on else {}
        lines = []
        for el in root.iter():
            tag = el.tag.rsplit("}", 1)[-1]
            if tag == "p":
                style = next((s.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", "") for s in el.iter()
                              if s.tag.endswith("}pStyle")), "")
                text = _texts(el)
                if text.strip():
                    m = re.match(r"(?i)heading\s*(\d)", style) or re.match(r"(?i)title", style)
                    lines.append(("#" * (int(m.group(1)) + 1 if m and m.groups() else 1) + " " + text) if m else text)
                for data, ext in (_blip_images(z, el, rels) if rels else []):
                    fig = desc.describe(data, ext)
                    if fig:
                        lines.append(fig)
    return "\n\n".join(lines).strip()


def read_pptx(path, desc=None):
    """Slides in order: title and text of every shape, tables as rows, then the speaker notes."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        pres = _xml(z, "ppt/presentation.xml")
        prels = _rels(z, "ppt/presentation.xml")
        rid = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        order = [prels.get(s.get(rid)) for s in pres.iter() if s.tag.endswith("}sldId")]
        slides = [s for s in order if s in names] or sorted(
            (n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
        out = []
        for i, name in enumerate(slides, 1):
            root = _xml(z, name)
            paras = []
            for el in root.iter():
                tag = el.tag.rsplit("}", 1)[-1]
                if tag == "tr":
                    cells = [_texts(c).strip() for c in el if c.tag.endswith("}tc")]
                    paras.append("| " + " | ".join(cells) + " |")
                elif tag == "p":
                    txt = _texts(el).strip()
                    if txt:
                        paras.append(txt)
            # table-cell paragraphs were also collected as plain paragraphs: drop those duplicates
            seen_rows = " ".join(p for p in paras if p.startswith("| "))
            paras = [p for p in paras if p.startswith("| ") or p not in seen_rows]
            for k in range(len(paras) - 1, -1, -1):          # header separator under the first row of each table
                if paras[k].startswith("| ") and (k == 0 or not paras[k - 1].startswith("| ")):
                    paras.insert(k + 1, "|" + "---|" * (paras[k].count(" | ") + 1))
            notes = ""
            for target in _rels(z, name).values():
                if "notesSlide" in target and target in names:
                    nroot = _xml(z, target)
                    notes = "\n".join(t for t in (_texts(p).strip() for p in nroot.iter() if p.tag.endswith("}p"))
                                      if t and not t.isdigit())
            title = paras[0] if paras and not paras[0].startswith("| ") else ""
            body = paras[1:] if title else paras
            figs = []
            if desc and desc.on:
                for data, ext in _blip_images(z, root, _rels(z, name)):
                    fig = desc.describe(data, ext, f"slide {i}")
                    if fig:
                        figs.append(fig)
            out.append(f"## Slide {i}" + (f": {title}" if title else "") + ("\n\n" + "\n".join(body) if body else "")
                       + "".join("\n\n" + f for f in figs) + (f"\n\n> Speaker notes: {notes}" if notes else ""))
        return "\n\n".join(out).strip()


def _col_index(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref or "A").group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(path, max_rows=2000):
    """Each sheet as a markdown table (values, not formulas). Very large sheets are cut at max_rows."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = [_texts(si) for si in _xml(z, "xl/sharedStrings.xml") if si.tag.endswith("}si")]
        wb = _xml(z, "xl/workbook.xml")
        wrels = _rels(z, "xl/workbook.xml")
        rid = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        out = []
        for sh in (s for s in wb.iter() if s.tag.endswith("}sheet")):
            target = wrels.get(sh.get(rid))
            if not target or target not in names:
                continue
            rows, cut = [], False
            for r in (e for e in _xml(z, target).iter() if e.tag.endswith("}row")):
                if len(rows) >= max_rows:
                    cut = True
                    break
                vals = {}
                for c in (e for e in r if e.tag.endswith("}c")):
                    typ, v = c.get("t"), next((e.text for e in c if e.tag.endswith("}v")), None)
                    if typ == "s" and v is not None and v.isdigit() and int(v) < len(shared):
                        v = shared[int(v)]
                    elif typ == "inlineStr":
                        v = _texts(c)
                    elif typ == "b":
                        v = "TRUE" if v == "1" else "FALSE"
                    if v not in (None, ""):
                        vals[_col_index(c.get("r"))] = str(v).replace("|", "\\|").replace("\n", " ")
                if vals:
                    rows.append(vals)
            if not rows:
                continue
            width = max(max(r) for r in rows) + 1
            grid = [[r.get(i, "") for i in range(width)] for r in rows]
            md = ["| " + " | ".join(grid[0]) + " |", "|" + "---|" * width] + ["| " + " | ".join(g) + " |" for g in grid[1:]]
            out.append(f"## Sheet: {sh.get('name')}\n\n" + "\n".join(md) + (f"\n\n(first {max_rows} rows only)" if cut else ""))
        return "\n\n".join(out).strip()


def read_epub(path, desc=None):
    """Chapters in reading order (the OPF spine), converted from XHTML."""
    import zipfile
    import posixpath
    with zipfile.ZipFile(path) as z:
        cont = _xml(z, "META-INF/container.xml")
        opf = next(e.get("full-path") for e in cont.iter() if e.tag.endswith("}rootfile"))
        root = _xml(z, opf)
        base = posixpath.dirname(opf)
        title = next((e.text for e in root.iter() if e.tag.endswith("}title") and e.text), "")
        author = next((e.text for e in root.iter() if e.tag.endswith("}creator") and e.text), "")
        manifest = {e.get("id"): e for e in root.iter() if e.tag.endswith("}item")}
        parts = []
        for ref in (e for e in root.iter() if e.tag.endswith("}itemref")):
            item = manifest.get(ref.get("idref"))
            if item is None or "html" not in (item.get("media-type") or ""):
                continue
            name = posixpath.normpath(posixpath.join(base, item.get("href", "").split("#")[0]))
            if name in z.namelist():
                html = _zip_read(z, name).decode("utf8", "replace")
                text = html_to_text(html).strip()
                if desc and desc.on:
                    for src in re.findall(r"""(?is)<(?:img|image)\b[^>]*?(?:src|xlink:href|href)\s*=\s*["']([^"']+)""", html):
                        iname = posixpath.normpath(posixpath.join(posixpath.dirname(name), src.split("#")[0]))
                        if iname in z.namelist():
                            fig = desc.describe(_zip_read(z, iname), Path(iname).suffix.lower(), f"chapter {len(parts) + 1}")
                            if fig:
                                text += "\n\n" + fig
                if text:
                    parts.append(text)
        head = (f"# {title}\n\n" if title else "") + (f"By {author}\n\n" if author else "")
        return (head + "\n\n".join(parts)).strip()


def ocr_engine(cfg, vault=None):
    """Which OCR will be used: 'tesseract', 'llm:<provider>' or '' (none available)."""
    mode = cfg.get("ocr", "auto")
    if mode == "off":
        return ""
    if mode in ("auto", "tesseract") and shutil.which(cfg.get("tesseract_cmd") or "tesseract"):
        return "tesseract"
    prov = cfg.get("ocr_provider")
    if mode in ("auto", "llm") and prov and prov in providers(cfg, vault):
        return "llm:" + prov
    return ""


OCR_PROMPT = ("Transcribe all text in this image exactly, in reading order. Keep headings, lists and table rows as markdown. "
              "Output only the text, no commentary. If there is no text, output nothing.")
VISION_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def tesseract_read(data, ext, cfg):
    """Run Tesseract on one image. Returns (text, mean word confidence 0-100, word count)."""
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / ("page" + (ext if ext in IMAGE_EXT else ".png"))
        f.write_bytes(data)
        r = subprocess.run([cfg.get("tesseract_cmd") or "tesseract", str(f), "stdout", "-l", cfg.get("ocr_lang") or "eng", "tsv"],
                           capture_output=True, timeout=300)
    if r.returncode != 0:
        raise OCRUnavailable("tesseract failed: " + r.stderr.decode("utf8", "ignore")[-300:])
    lines, confs, key, para = [], [], None, None
    for row in r.stdout.decode("utf8", "replace").splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or not c[11].strip():
            continue
        try:
            conf = float(c[10])
        except ValueError:
            continue
        if conf >= 0:
            confs.append(conf)
        k, pk = (c[2], c[3], c[4]), (c[2], c[3])           # block, paragraph, line
        if k != key:
            if para is not None and pk != para:
                lines.append("")
            lines.append(c[11])
            key, para = k, pk
        else:
            lines[-1] += " " + c[11]
    return "\n".join(lines).strip(), (sum(confs) / len(confs) if confs else 0.0), len(confs)


def _vision_read(data, ext, cfg, vault, private, label):
    p = providers(cfg, vault)[cfg["ocr_provider"]]
    if p["cloud"] and private:
        raise OCRUnavailable("this source is private and the OCR provider is a cloud model")
    mime = VISION_MIME.get(ext)
    if not mime:
        raise OCRUnavailable(f"{ext} images can only be read with tesseract")
    client = LLM(p)
    if vault is not None:
        t0 = time.time()
        def rec(last, ms):
            usd, exact = cost_of(last, price_for(cfg, p, p["model"])) if p["cloud"] else (0.0, True)
            Meter(vault).record(run=f"ocr-{int(t0)}", op="ocr", label=label, task="ocr", provider=p["name"], model=p["model"],
                                cloud=p["cloud"], **{k: last.get(k, 0) for k in ("in", "out", "cache_read", "cache_write", "reasoning")},
                                usd=usd, exact=exact, ms=ms, ok=True)
        client.on_call = rec
    return client.chat("You are a careful OCR engine.", OCR_PROMPT, images=[(data, mime)]).strip()


def ocr_image(data, ext, cfg, vault=None, private=False, label="image", log=None):
    """Text in one image (bytes). Tesseract first; pages it is unsure about (handwriting, poor scans) are re-read
    by the vision model in ocr_provider when one is set. Raises OCRUnavailable when no engine can read it."""
    eng = ocr_engine(cfg, vault)
    if eng == "tesseract":
        text, conf, words = tesseract_read(data, ext, cfg)
        prov = cfg.get("ocr_provider")
        low = conf < float(cfg.get("ocr_min_confidence", 60)) or words < 3
        if low and cfg.get("ocr", "auto") == "auto" and prov and prov in providers(cfg, vault):
            try:
                better = _vision_read(data, ext, cfg, vault, private, label)
                if log:
                    log(f"  {label}: tesseract {conf:.0f}% sure → re-read with {prov}")
                return better
            except (OCRUnavailable, LLMError) as e:
                if log:
                    log(f"  ⚠ {label}: tesseract {conf:.0f}% sure; {prov} could not help ({e}) — keeping tesseract's text")
        elif low and log and words:
            log(f"  ⚠ {label}: tesseract is only {conf:.0f}% sure (handwriting or a poor scan?). Set ocr_provider to a vision "
                "model to re-read pages like this.")
        return text
    if eng.startswith("llm:"):
        return _vision_read(data, ext, cfg, vault, private, label)
    raise OCRUnavailable("no OCR engine: install tesseract (https://tesseract-ocr.github.io) or set \"ocr_provider\" to a "
                         "vision model, e.g. wisewiki.py provider add vision -t ollama --model qwen2.5vl")


DESCRIBE_PROMPT = (
    "Describe this image for a knowledge base, in 2 to 5 plain sentences. Say what kind of image it is (chart, diagram, "
    "photo, screenshot, table, map, drawing) and its title if it has one. Then the content that matters: for a chart the "
    "chart type, axes and units, and the main trend or key values; for a diagram the parts and how they connect; for a "
    "photo the people, objects and setting; for a table its columns and what it shows. Copy short labels exactly. Do not "
    "guess anything that is not visible. Start directly with the description, no preamble. If the image is only "
    "decorative (a logo, icon, divider, background or bullet), reply with exactly: DECORATIVE")


def _img_size(data):
    """(width, height) for PNG, GIF and JPEG bytes without any imaging library; None if unknown."""
    import struct
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", data[6:10])
        if data[:2] == b"\xff\xd8":
            i = 2
            while i < len(data) - 9:
                if data[i] != 0xFF:
                    i += 1; continue
                marker = data[i + 1]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    except Exception:
        return None
    return None


class Describer:
    """Turns images inside a source into short text descriptions (figure callouts) with the vision_provider model.
    Small or decorative images are skipped, results are cached by image hash, and every call is metered."""

    def __init__(self, vault, cfg, private=False, log=print, label="source"):
        self.vault, self.cfg, self.private, self.log, self.label = vault, cfg, private, log, label
        self.n = self.done = self.skipped = 0
        self.seen = {}
        name = cfg.get("vision_provider") or ""
        self.why_off = ""
        self.prov = None
        if cfg.get("describe_images", "auto") == "off" or not name:
            self.why_off = "off"
        else:
            provs = providers(cfg, vault)
            if name not in provs:
                self.why_off = f"vision_provider '{name}' is not a configured provider"
            elif provs[name]["cloud"] and private:
                self.why_off = "this source is private and the vision model is a cloud model"
            else:
                self.prov = provs[name]
        if self.why_off and self.why_off != "off" and log:
            log(f"  ⚠ image descriptions skipped: {self.why_off}")
        self.cache_file = vault.root / ".wisewiki" / "vision-cache.json" if vault is not None else None
        self._cache = None

    @property
    def on(self):
        return self.prov is not None

    def cache(self):
        if self._cache is None:
            try:
                self._cache = json.loads(self.cache_file.read_text("utf8")) if self.cache_file and self.cache_file.exists() else {}
            except ValueError:
                self._cache = {}
        return self._cache

    def describe(self, data, ext, where=""):
        """A '> [!figure]' callout for one image, or '' when skipped."""
        if not self.on or not data:
            return ""
        ext = (ext or "").lower()
        if ext == ".jpe":
            ext = ".jpeg"
        mime = VISION_MIME.get(ext)
        size = _img_size(data)
        if not mime or len(data) < int(self.cfg.get("describe_min_bytes") or 0) or (size and min(size) < 64):
            self.skipped += 1
            return ""
        key = hashlib.sha256(data).hexdigest()
        if key in self.seen:                                  # the same image twice in one file (a logo on every slide)
            return ""
        if self.done >= int(self.cfg.get("describe_max_images") or 20):
            self.skipped += 1
            return ""
        ck = f"{self.prov['name']}:{self.prov['model']}:{key}"
        text = self.cache().get(ck)
        if text is None:
            client = LLM(self.prov)
            if self.vault is not None:
                t0 = time.time()
                cfg, p, label = self.cfg, self.prov, self.label
                def rec(last, ms):
                    usd, exact = cost_of(last, price_for(cfg, p, p["model"])) if p["cloud"] else (0.0, True)
                    Meter(self.vault).record(run=f"describe-{int(t0)}", op="describe", label=label, task="describe", provider=p["name"],
                                             model=p["model"], cloud=p["cloud"], **{k: last.get(k, 0) for k in ("in", "out", "cache_read", "cache_write", "reasoning")},
                                             usd=usd, exact=exact, ms=ms, ok=True)
                client.on_call = rec
            try:
                text = client.chat("You describe images precisely and briefly.", DESCRIBE_PROMPT, images=[(data, mime)]).strip()
            except LLMError as e:
                self.log(f"  ⚠ could not describe an image{(' (' + where + ')') if where else ''}: {e}")
                self.skipped += 1
                return ""
            text = re.sub(r"\s+", " ", re.sub(r"^```\w*|```$", "", text)).strip()
            self.cache()[ck] = text
            if self.cache_file:
                self.cache_file.parent.mkdir(parents=True, exist_ok=True)
                self.cache_file.write_text(json.dumps(self._cache, ensure_ascii=False), "utf8")
        self.seen[key] = True
        if not text or text.upper().startswith("DECORATIVE"):
            self.skipped += 1
            return ""
        self.done += 1
        return f"> [!figure] Figure {self.done}" + (f" ({where})" if where else "") + f"\n> {text}"

    def summary(self):
        if self.done or self.skipped:
            return f"  🖼 described {self.done} image(s) with {self.prov['name']}" + (f", skipped {self.skipped} (small, decorative or repeated)" if self.skipped else "")
        return ""


def _pdf_page_images(path, index):
    """Images for one PDF page (0-based): a full-page render via pdftoppm when available, else the page's embedded images."""
    import subprocess
    import tempfile
    if shutil.which("pdftoppm"):
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(["pdftoppm", "-r", "200", "-png", "-f", str(index + 1), "-l", str(index + 1), str(path), f"{td}/p"],
                               capture_output=True, timeout=300)
            files = sorted(Path(td).glob("p*.png"))
            if r.returncode == 0 and files:
                return [(files[0].read_bytes(), ".png")]
    from pypdf import PdfReader
    page = PdfReader(str(path)).pages[index]
    out = []
    try:
        for img in page.images:
            out.append((img.data, Path(img.name).suffix.lower() or ".png"))
    except Exception:
        pass
    return out


def read_pdf(path, cfg, vault=None, log=print, private=False, desc=None):
    try:
        from pypdf import PdfReader  # optional: pip install pypdf
    except ImportError:
        raise SystemExit("PDF support needs pypdf:  pip install pypdf   (or convert the PDF to text/markdown)")
    reader = PdfReader(str(path))
    texts = [(pg.extract_text() or "").strip() for pg in reader.pages]
    scanned = [i for i, s in enumerate(texts) if len(re.sub(r"\s", "", s)) < 25]
    if scanned and cfg.get("ocr", "auto") != "off":
        eng = ocr_engine(cfg, vault)
        if not eng:
            log(f"  ⚠ {len(scanned)} of {len(texts)} pages have no text layer (scanned?). Install tesseract, or set ocr_provider "
                "to a vision model, to read them.")
        else:
            limit = int(cfg.get("ocr_max_pages") or 300)
            log(f"  OCR: {min(len(scanned), limit)} page(s) with {eng}")
            for n, i in enumerate(scanned[:limit]):
                try:
                    parts = [ocr_image(d, e, cfg, vault, private, label=f"p{i + 1}", log=log) for d, e in _pdf_page_images(path, i)]
                    texts[i] = "\n\n".join(x for x in parts if x)
                except (OCRUnavailable, LLMError) as e:
                    log(f"  ⚠ OCR page {i + 1}: {e}")
                    break
            if len(scanned) > limit:
                log(f"  ⚠ OCR stopped after {limit} pages (ocr_max_pages)")
    if desc and desc.on:                                      # figures on pages that have a text layer
        for i, pg in enumerate(reader.pages):
            if i in scanned:
                continue
            try:
                imgs = [(im.data, Path(im.name).suffix.lower() or ".png") for im in pg.images]
            except Exception:
                imgs = []
            for data, ext in imgs:
                fig = desc.describe(data, ".jpeg" if ext in (".jpg", ".jpe") else ext, f"page {i + 1}")
                if fig:
                    texts[i] = (texts[i] + "\n\n" + fig).strip()
    return "\n\n".join(s for s in texts if s).strip()


def read_source(path, vault=None, log=print, private=False):
    """Plain text of a source file: text formats as-is, documents converted, scanned pages and images OCR'd."""
    path = Path(path)
    ext = path.suffix.lower()
    cfg = vault.config() if vault is not None else dict(DEFAULT_CONFIG)
    desc = Describer(vault, cfg, private, log, label=path.name) if ext in (".pdf", ".docx", ".pptx", ".epub") or ext in IMAGE_EXT else None
    try:
        out = None
        if ext == ".pdf":
            out = read_pdf(path, cfg, vault, log, private, desc)
        elif ext == ".docx":
            out = read_docx(path, desc)
        elif ext == ".pptx":
            out = read_pptx(path, desc)
        elif ext == ".xlsx":
            return read_xlsx(path)
        elif ext == ".epub":
            out = read_epub(path, desc)
        if out is not None:
            if desc and desc.summary():
                log(desc.summary())
            return out
    except (KeyError, StopIteration) as e:
        raise SystemExit(f"{path.name}: not a valid {ext} file ({e})")
    except Exception as e:
        if type(e).__name__ in ("BadZipFile", "ParseError"):
            raise SystemExit(f"{path.name}: not a valid {ext} file ({e})")
        raise
    if ext in IMAGE_EXT:
        data = path.read_bytes()
        fig = desc.describe(data, ext, path.name) if desc and desc.on else ""
        try:
            log(f"  OCR: image with {ocr_engine(cfg, vault) or 'no engine'}")
            text = ocr_image(data, ext, cfg, vault, private, label=path.name, log=log)
        except OCRUnavailable as e:
            if not fig:
                raise SystemExit(f"{path.name}: {e}")
            text = ""
        if fig:
            log(f"  🖼 described the image with {desc.prov['name']}")
        return (fig + ("\n\n## Text in the image\n\n" + text if text.strip() else "")) if fig else text
    raw = path.read_bytes().decode("utf8", errors="replace")
    if ext in (".html", ".htm"):
        return html_to_text(raw)
    return raw
