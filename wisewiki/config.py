"""wisewiki.config: Paths, defaults and constants shared by every module."""

import os
import re
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent            # the wisewiki package
VIEWER = PKG_DIR / "viewer" / "index.html"
CLIP_PAGE = PKG_DIR / "viewer" / "clip.html"
# Where notebooks, keys and usage live by default: the checkout folder when run from source (it has the
# wisewiki.py launcher next to the package), otherwise ~/WiseWiki (a pip install). WISEWIKI_HOME overrides both.
LAUNCHER = PKG_DIR.parent / "wisewiki.py"
APP_DIR = PKG_DIR.parent if LAUNCHER.exists() else Path.home() / "WiseWiki"

DEFAULT_CONFIG = {
    "backend": "ollama",              # "ollama" or "openai" (any OpenAI-compatible local server)
    "base_url": "http://localhost:11434",
    "model": "llama3.1:8b",
    "api_key": "",
    "temperature": 0.2,
    "num_ctx": 16384,                 # Ollama context window
    "max_source_chars": 24000,        # longer sources are condensed in chunks first
    "max_pages_per_ingest": 8,
    "max_query_pages": 6,
    "timeout_seconds": 900,
    # ── optional cloud models (Claude, OpenAI, Grok…) ──
    "providers": {},                  # overrides/additions to PROVIDER_PRESETS, e.g. {"claude": {"model": "…"}}
    "routing": {},                    # task -> provider, e.g. {"write": "claude", "answer": "claude"}; default "local"
    "private_topics": [],             # sources/questions under these topics never leave the machine
    "fallback_to_local": True,        # if a cloud call fails, retry it with the local model
    "profile": "custom",              # local | auto | hybrid | cloud | custom (= "routing" above)
    "cloud_provider": "claude",       # which cloud provider the auto/hybrid/cloud profiles use
    "max_cloud_usd_per_run": 0,       # spending cap per ingest/query/lint (0 = no cap); then local takes over
    "profiles": {},                   # your own named profiles: {"research": {"write": ["claude", "openai"], …}}
    "budget": {},                     # {"daily_usd": 2, "monthly_usd": 20, "warn_at": 0.8} — cloud stops at the limit
    "prices": {},                     # extra/override USD per 1M tokens: {"model-id": [input, output]}
    # ── reading scanned PDFs and images ──
    "ocr": "auto",                    # auto (tesseract, else ocr_provider) | tesseract | llm | off
    "ocr_lang": "eng",                # tesseract languages, e.g. "eng+deu"
    "ocr_provider": "",               # a vision-capable provider for OCR when tesseract is missing, e.g. a local llava/qwen-vl
    "ocr_max_pages": 300,             # stop OCR after this many pages per file
    "search_index": True,             # SQLite full-text index for picking pages (falls back to a plain scan if off)
    "embed_model": "",                # optional: an embedding model for meaning-based search, e.g. "nomic-embed-text"
    "embed_provider": "local",        # which provider serves it (private pages never go to a cloud one)
    "ocr_min_confidence": 60,         # Tesseract pages below this average word confidence go to ocr_provider
    "stale_days": 365,                # pages not updated for this long lose a confidence level and show up in lint
    "output_max_pages": 25,           # pages an output (report, study guide, slides…) is built from
    "hook_timeout": 60,               # seconds a hook script may run
    "import_max_files": 200,          # per bulk import (git / sitemap); the Wayback Machine takes at most 50 versions
    # ── graph-aware retrieval: search finds seed pages, then their typed neighbours one hop out join the ranking ──
    "graph_expand": True,
    "graph_weight": 0.6,              # how much the graph list counts against the search list in the merge
    "graph_weights": {"defines": 1.0, "supports": 0.9, "contradicts": 0.9, "part_of": 0.8, "extends": 0.8, "evaluates": 0.7,
                      "uses": 0.6, "supersedes": 0.6, "mentions": 0.3, "link": 0.4, "backlink": 0.3},
    "slide_max_bullets": 6,           # longer slides are split by code
    # ── image descriptions: a vision model describes figures, charts and photos inside sources ──
    "vision_provider": "",            # a vision-capable provider, e.g. a local qwen2.5vl / llava ("" = off)
    "describe_images": "auto",        # auto: on when vision_provider is set · off
    "describe_max_images": 20,        # per source file
    "describe_min_bytes": 5000,       # smaller images (icons, bullets, logos) are skipped
    # ── research: find and save web sources (never writes wiki pages) ──
    "research_provider": "searxng",   # searxng (local, free) | brave | tavily
    "searxng_url": "http://127.0.0.1:8888",
    "research_results": 5,            # sources to save per research run
    "research_min_chars": 800,        # pages with less readable text than this are skipped as too thin
    "research_allow": [],             # if set, only these domains (and their subdomains) are saved
    "research_block": [],             # never save these domains
    "search_prices": {"searxng": 0, "brave": 0.005, "tavily": 0.008},   # USD per search request
    # ── deep research: parallel angles, rounds, budgets ──
    "deep_workers": 4,                # parallel searches/fetches
    "search_concurrency": {"searxng": 2, "brave": 4, "tavily": 4},   # at most this many requests at once per engine
    "deep_per_round": 5,              # new sources to save per round (8 with --deep)
    "deep_max_sources": 40,           # stop after this many new sources
    "deep_max_rounds": 30,
    "deep_max_usd": 1.0,              # stop when search + model spend for the run reaches this (0 = no cap)
    # ── typed relationships between pages (proposed by the LLM, checked and applied by code) ──
    "relations": "auto",              # auto: apply high/medium-confidence links, queue low ones · review: queue all · off
    "relation_types": {
        "extends": "builds on, expands or refines the other page",
        "supports": "gives evidence or arguments for the other page",
        "contradicts": "conflicts with a claim on the other page",
        "uses": "uses the other as a method, tool, dependency or mechanism",
        "part_of": "is a component, section or sub-part of the other",
        "defines": "explicitly defines the other",
        "evaluates": "assesses, benchmarks, reviews or critiques the other",
        "supersedes": "replaces or makes the other (partly) obsolete",
        "mentions": "names the other without it being central",
    },
}

TYPE_DIRS = {"source": "sources", "entity": "entities", "concept": "concepts", "analysis": "analyses", "topic": "topics",
             "output": "outputs"}
SPECIAL = {"index", "log", "overview", "lint report", "timeline"}
REV_DIR = "_revisions"     # raw/_revisions/<path>/<when>-<sha>.<ext>: earlier versions of a re-fetched source, never changed

TEXT_EXT = {".md", ".markdown", ".txt", ".text", ".csv", ".tsv", ".json", ".yaml", ".yml",
            ".html", ".htm", ".xml", ".rst", ".org", ".tex", ".py", ".js", ".ts", ".log"}
DOC_EXT = {".pdf", ".docx", ".pptx", ".xlsx", ".epub"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".gif", ".bmp"}
SOURCE_EXT = TEXT_EXT | DOC_EXT | IMAGE_EXT          # everything ingest can read
WIKILINK_RE = re.compile(r"!?\[\[([^\]\|#\n]+)(#[^\]\|\n]*)?(\|[^\]\n]*)?\]\]")
STOP = set("""a an the and or but if then else of to in on at by for with from as is are was were be been being
this that these those it its into about over under than so such not no yes can could should would will just
what which who whom whose when where why how do does did done have has had i you he she they we me my your our
their them his her also more most other some any all each very""".split())


# ───────────────────────────── vault ─────────────────────────────

def _env(name, default=None):
    """WISEWIKI_<name>, or the pre-0.22 LLMWIKI_<name> (the app was called LLM Wiki)."""
    v = os.environ.get("WISEWIKI_" + name)
    return v if v is not None else os.environ.get("LLMWIKI_" + name, default)


# ───────────────────────────── notebooks (separate wikis per domain) ─────────────────────────────
# A *library* is a home folder holding notebooks.json plus shared state: API keys (.secrets.json),
# the usage ledger and budgets (.wisewiki/). Each *notebook* is a full vault (raw/, wiki/, AGENTS.md,
# wisewiki.json), so domains never mix; topics are tags *inside* one notebook.

LIB_HOME = Path(_env("HOME", APP_DIR))


# ───────────────────────────── MCP server (read-only) ─────────────────────────────
# `wisewiki.py mcp` lets other AI tools (Claude Desktop, Claude Code, Cursor, …) search and read this wiki over the
# Model Context Protocol (JSON-RPC on stdin/stdout). Strictly read-only: no tool writes anything. Private pages are
# left out unless --include-private; `ask_wiki` (which runs your own model) only with --allow-ask.

APP_VERSION = "0.23"
MCP_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")


# ───────────────────────────── research ─────────────────────────────
# Research only FINDS and SAVES sources into raw/web/. It never writes wiki pages: you decide what to ingest.

SEARCH_PROVIDERS = {
    "searxng": {"label": "SearXNG (self-hosted, free)", "key_env": None},
    "brave": {"label": "Brave Search API", "key_env": "BRAVE_API_KEY", "url": "https://api.search.brave.com/res/v1/web/search"},
    "tavily": {"label": "Tavily", "key_env": "TAVILY_API_KEY", "url": "https://api.tavily.com/search"},
}
