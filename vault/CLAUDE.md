See AGENTS.md — it is the schema for this wiki. Follow it exactly.

# Wiki schema (AGENTS.md)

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
