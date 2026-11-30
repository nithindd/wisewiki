"""wisewiki.scaffold: Creating a new vault."""

import json

from .config import DEFAULT_CONFIG
from .llm import PROVIDER_PRESETS, TASKS
from .vault import Vault


# ───────────────────────────── init ─────────────────────────────

SCHEMA_MD = """# Wiki schema (AGENTS.md)

This vault is an **LLM Wiki** in the style described by Andrej Karpathy: the LLM incrementally *compiles*
raw sources into a persistent, interlinked markdown wiki, instead of re-deriving answers from raw documents
on every question. Knowledge compounds. This file tells any LLM agent (the built-in `wisewiki.py`, Claude Code,
Codex, Cursor, …) how the wiki is organized. Edit it to fit your domain — it is co-evolved by you and the LLM.

## Layers
- `raw/` — immutable source documents (articles, papers, notes, transcripts). The LLM reads but never edits them.
- `wiki/` — LLM-owned markdown pages. Humans browse; the LLM writes.
- `AGENTS.md` — this schema.

## Page types and folders
| type | folder | what it is |
|---|---|---|
| source | `wiki/sources/` | one summary page per ingested raw file (frontmatter `raw:` points at the file) |
| entity | `wiki/entities/` | people, organizations, products, places, works |
| concept | `wiki/concepts/` | ideas, methods, topics, events |
| analysis | `wiki/analyses/` | answers to questions, comparisons, syntheses filed back into the wiki |
| topic | `wiki/topics/` | hub page per topic; its member list is regenerated, text above the line is the user's |

This vault is one **notebook**: keep it to a single domain. Other domains live in other notebooks;
**topics** are tags for sub-areas inside this notebook (`topics:` property, hub pages in `wiki/topics/`).

Special pages: `wiki/index.md` (catalog of every page with a one-line summary — read it first),
`wiki/log.md` (append-only history: `## [YYYY-MM-DD HH:MM] ingest | Title`), `wiki/overview.md` (yours).

## Conventions
- File name == page title (Title Case, no `/ : # [ ] |`). Link pages with `[[Exact Title]]`.
- Every page starts with YAML frontmatter: `title`, `type`, `summary` (one line), `sources` (list of source
  page titles), `topics` (list, optional), `created`, `updated`.
- Web pages are captured as snapshots in `raw/web/` with `source_url`; their source pages carry `url`.
- Every entity/concept page ends with `## Sources` linking the source pages its facts came from.
- Cite claims: end each paragraph or bullet that states a fact with a footnote marker `[^1]`, defined once at the
  end of the page as `[^1]: [[Source Title]]` (only source pages). Code renumbers footnotes and reports uncited claims.
- Page confidence (low/medium/high) is computed by code from the number of sources, contradictions and age;
  it is shown in the viewer and in `index.jsonl` — never write it into a page by hand.
- Contradictions are never silently overwritten: keep both claims and add a `> [!warning] Contradiction` callout.
- Dated events go in a `## Timeline` section, one bullet per event, oldest first: `- 2023-04-04: what happened[^1]`
  (YYYY or YYYY-MM when the day or month is unknown). Code checks the dates, sorts the lines, and builds
  `timeline.md` and the topic hubs' timelines from these sections. Only dates stated in a source.
- `> [!figure]` callouts in a source's text are image descriptions written by the vision model: treat them as
  what the image shows, not as claims the author wrote.
- Typed relationships live in the FROM page's frontmatter as `relations: [{"type", "to", "evidence", "confidence"}]`.
  Allowed types are listed in `wisewiki.json` → `relation_types` (default: extends, supports, contradicts, uses,
  part_of, defines, evaluates, supersedes, mentions). The LLM proposes them; code checks and applies them.
- Prefer updating an existing page over creating a near-duplicate.
- Pages marked `private: true` (or in a private topic) must never be sent to a cloud model.
- Never delete files outright: removals go to `.trash/` so they can be restored.

## Workflows
- **Ingest**: read the source → write its source page → create/update entity & concept pages → cross-link →
  update `index.md` → append to `log.md`.
- **Query**: read `index.md` → open relevant pages → answer with `[[citations]]` → optionally file the answer as
  an analysis page so explorations compound.
- **Research**: search the web → save the best results into `raw/web/` with provenance (query, rank, provider) →
  stop. Research never writes wiki pages; the person chooses which saved sources to ingest.
- **Lint**: find broken links, orphans, thin pages, contradictions, missing pages and connections.

## Domain notes
(Describe what this wiki is about, what to emphasize, and what to ignore.)
"""

OVERVIEW_MD = """---
title: "overview"
type: overview
---

# Overview

This page is yours — write what this wiki is about and what you want to learn. The LLM maintains everything else.

- [[index]] — catalog of every page
- [[log]] — what has been ingested, asked and linted, in order
- [[lint report]] — latest health check

## How to grow it
1. Drop files into `raw/` (or use **Ingest** in the viewer).
2. Run `python wisewiki.py ingest --all` — the local LLM writes source, entity and concept pages and links them.
3. Ask questions with **Ask** (or `python wisewiki.py query "…" --save`) and file good answers back in.
4. Run **Lint** now and then.
"""

SAMPLE_RAW = """# The LLM Wiki pattern — notes

These notes describe a way of building a personal knowledge base with a large language model, popularised by
Andrej Karpathy in April 2026 in a post called "LLM Knowledge Bases" and a follow-up GitHub gist, "LLM Wiki".

## The problem with plain retrieval
Typical document chat and retrieval-augmented generation (RAG) re-discover knowledge from scratch on every
question: chunks are fetched, stitched together and thrown away. Nothing accumulates.

## The idea
Instead of retrieving from raw documents at query time, the LLM incrementally compiles sources into a
persistent wiki of markdown files: a summary page per source, pages for entities and concepts, cross-references
via wikilinks, and an index. When a new source arrives the LLM updates every relevant page, notes contradictions
and strengthens the synthesis. The knowledge is compiled once and kept current.

## Three layers
1. Raw sources — immutable documents the human curates.
2. The wiki — markdown pages that the LLM writes and maintains.
3. The schema — a file such as AGENTS.md or CLAUDE.md that tells the agent the conventions and workflows.

## Operations
- Ingest: process a new source into the wiki.
- Query: answer questions against the wiki and file valuable answers back in, so explorations compound.
- Lint: periodically health-check the wiki for contradictions, stale claims, orphan pages and missing links.

## Tools
Obsidian is used as the viewer — Karpathy's phrase is that Obsidian is the IDE, the LLM is the programmer and the
wiki is the codebase. Its graph view shows how pages connect. At modest scale (around a hundred articles) the
index file is enough for navigation, without embeddings or a vector database. Karpathy reported a research wiki
growing to roughly 100 articles and 400,000 words.

## Why it works
Humans abandon wikis because the bookkeeping — updating cross-references, keeping summaries current — grows
faster than the value. LLMs do not get bored of bookkeeping, so the maintenance cost drops to near zero.
"""


def default_config_json():
    cfg = {k: DEFAULT_CONFIG[k] for k in ("backend", "base_url", "model", "num_ctx", "temperature",
                                          "max_source_chars", "max_pages_per_ingest", "max_query_pages")}
    cfg["providers"] = {name: {"model": p["model"]} for name, p in PROVIDER_PRESETS.items()}
    cfg["routing"] = {t: "local" for t in TASKS}
    cfg["private_topics"] = []
    cfg["fallback_to_local"] = True
    cfg["profile"] = "custom"
    cfg["cloud_provider"] = "claude"
    cfg["max_cloud_usd_per_run"] = 0
    cfg["relations"] = DEFAULT_CONFIG["relations"]
    cfg["relation_types"] = DEFAULT_CONFIG["relation_types"]
    return json.dumps(cfg, indent=2) + "\n"


def init_vault(root, force=False, sample=True, description="", settings_from=None):
    """Create a vault. sample=False skips the bundled example source (used for new notebooks);
    settings_from=<Vault> copies its model/routing settings (wisewiki.json)."""
    v = Vault(root)
    for d in ["raw", "wiki/sources", "wiki/entities", "wiki/concepts", "wiki/analyses"]:
        (v.root / d).mkdir(parents=True, exist_ok=True)
    schema = SCHEMA_MD
    if description:
        schema = schema.replace("(Describe what this wiki is about, what to emphasize, and what to ignore.)", description)
    overview = OVERVIEW_MD
    if description:
        overview = overview.replace("This page is yours — write what this wiki is about and what you want to learn.",
                                    f"{description}\n\nThis page is yours — refine what this wiki is about and what you want to learn.")
    settings = default_config_json()
    if settings_from is not None and (settings_from.root / "wisewiki.json").exists():
        settings = (settings_from.root / "wisewiki.json").read_text("utf8")
    files = {
        v.root / "AGENTS.md": schema,
        v.root / "CLAUDE.md": "See AGENTS.md — it is the schema for this wiki. Follow it exactly.\n\n" + schema,
        v.wiki / "overview.md": overview,
        v.root / "wisewiki.json": settings,
    }
    if sample:
        files[v.raw / "llm-wiki-pattern.md"] = SAMPLE_RAW
    for f, content in files.items():
        if force or not f.exists():
            f.write_text(content, "utf8")
    if not (v.wiki / "log.md").exists():
        v.log("init", "vault created")
    v.rebuild_index()
    return v
