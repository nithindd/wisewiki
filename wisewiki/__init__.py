"""
WiseWiki: a fully local, Karpathy-style "LLM Wiki".
wisewiki — WiseWiki, a fully local, Karpathy-style "LLM Wiki".

  raw/   your immutable sources (you add, the LLM only reads)
  wiki/  LLM-maintained markdown pages with [[wikilinks]] (Obsidian compatible)
  AGENTS.md  the schema: conventions the LLM follows

Commands
  wisewiki init                 create a fresh vault
  wisewiki ingest FILE [FILE…]  compile sources into the wiki
  wisewiki ingest --all         ingest every raw/ file not yet ingested
  wisewiki query "question" [--save]
  wisewiki lint [--fix] [--llm]
  wisewiki serve [--port 8787] [--auto]   Obsidian-like viewer at http://127.0.0.1:8787
  wisewiki status

Only the Python standard library is required. The LLM runs locally through
Ollama (default) or any OpenAI-compatible local server (LM Studio, llama.cpp,
vLLM, Jan, LocalAI). Nothing leaves your machine.

Run it with `python wisewiki.py <command>` from a checkout, `python -m wisewiki <command>`, or `wisewiki <command>`
after `pip install .`.

The package is layered: each module imports only modules listed before it below (a handful of functions use a
local import where two modules need each other). Everything is also available from the package itself, so
`import wisewiki; wisewiki.ingest(vault, …)` keeps working as it did when WiseWiki was one file.
"""
from importlib import import_module as _import_module

MODULES = (
    "config",
    "util",
    "llm",
    "metering",
    "readers",
    "vault",
    "routing",
    "settings",
    "privacy",
    "prompts",
    "jobs",
    "relations",
    "search",
    "quality",
    "timeline",
    "hooks",
    "revisions",
    "web",
    "topic_ops",
    "answering",
    "ingestion",
    "importer",
    "evaluation",
    "inbox",
    "outputs",
    "retraction",
    "web_research",
    "deep",
    "linting",
    "mcp",
    "scaffold",
    "server",
    "cli",
)

for _name in MODULES:
    _mod = _import_module(f"{__name__}.{_name}")
    globals().update({k: v for k, v in vars(_mod).items() if not k.startswith("__") and k not in MODULES})
del _name, _mod

__version__ = APP_VERSION  # noqa: F821  (from wisewiki.config)
