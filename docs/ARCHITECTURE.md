# Architecture

This page describes how WiseWiki is built. GitHub renders the Mermaid diagrams below. The design rule behind all of them: **the LLM writes the prose, and plain code does anything that must always be correct.** That covers links, the index, the log, topic hubs and frontmatter.

## At a glance

| Layer | Pieces | Notes |
|---|---|---|
| Browser | viewer (`wisewiki/viewer/index.html`), clip window (`clip.html`), bookmarklet | vanilla JS, no CDN; talks only to `127.0.0.1:8787` |
| Server | CLI, HTTP API, MCP, job runner | one Python process, standard library only |
| Services | `Ingestor`, `Answerer`, `Linter`, `Researcher`, `TopicManager`, `Outputs`… | one class per area, from `vault.<name>`; the CLI, API and MCP call the same ones |
| Core | `Vault`, `Library`, `Router`, `LLM`, `Meter`, index/log/hubs | deterministic bookkeeping; the LLM only writes prose |
| Storage | notebooks (markdown folders), `notebooks.json`, `.secrets.json`, `.wisewiki/usage.jsonl` | markdown is the source of truth |
| Search | per-notebook `.wisewiki/search.db` (SQLite FTS5, BM25) | a disposable cache, updated incrementally |
| Readers | text, html, docx, pptx, xlsx, epub, pdf, images | stdlib zip/XML parsing; OCR via Tesseract or a vision model |
| Models | local (Ollama or OpenAI-compatible), optional Claude / OpenAI / Grok | chosen per step by the router |

## 1. System overview

![Architecture overview](images/architecture.png)

(Source: [`images/architecture.svg`](images/architecture.svg).)

Everything runs on one machine. The browser talks only to `127.0.0.1:8787`. The server reads and writes markdown in the **active notebook**, and its router sends each model call to the local LLM or, when your mode says so, to a cloud provider. Two paths are opt-in: a cloud mode, and fetching a URL you ingest.

```mermaid
flowchart TB
  subgraph Browser["Your browser"]
    V["Wiki viewer<br/><small>tree · graph · ask · models · usage</small>"]
    C["Clip window<br/><small>clip.html</small>"]
    B["Bookmarklet<br/><small>runs on any site</small>"]
    B -- postMessage --> C
  end
  subgraph Server["wisewiki.py · 127.0.0.1:8787"]
    CLI["CLI"]
    API["HTTP API<br/><small>host + CSRF guard</small>"]
    J["Job runner<br/><small>threads + write lock</small>"]
    E["Engine<br/><small>ingest · query · lint · topics</small>"]
    R{"Router + Meter<br/><small>model per step</small>"}
    API --> J --> E --> R
    CLI --> E
  end
  V --> API
  C --> API
  E --> D[("Library on disk<br/>notebooks · keys · usage")]
  R --> L["Local LLM<br/><small>Ollama / LM Studio / llama.cpp</small>"]
  R -. opt-in, per step .-> CL["Cloud LLM<br/><small>Claude · OpenAI · Grok</small>"]
  E -. URL fetch only .-> I(("Internet"))
```

## 2. The `wisewiki` package

The code is a package of small modules (standard library only). `wisewiki.py` in the checkout is a three-line launcher; `python -m wisewiki` and the `wisewiki` command after `pip install .` run the same `cli.main`.

**Layers.** Each module imports only modules listed before it in `wisewiki/__init__.py` (`MODULES`); a test enforces this. Where two modules genuinely need each other (a vault reading page confidence, a topic move re-ingesting), the later one is imported inside the function that needs it. The package re-exports every name, so `import wisewiki; wisewiki.ingest(vault, …)` works as it did when WiseWiki was one file.

| Layer | Modules |
|---|---|
| Foundations | `config` (paths, defaults, constants) · `util` (text, dates, frontmatter, `VaultService`) |
| Models and money | `llm` (providers, `LLM` client) · `metering` (`Meter`, budgets, search limits, page usage → `Usage`) |
| Files | `readers` (PDF, Office, EPUB, OCR, `Describer`) · `vault` (`Vault`, `Library`) |
| Configuration | `routing` (`Router`, profiles) · `settings` (`Settings`) · `privacy` (`Privacy`) · `prompts` · `jobs` |
| Knowledge | `relations` (`Relations`) · `search` (`SearchIndex`, `Retrieval`) · `quality` (citations, confidence) · `timeline` (`Timeline`) |
| Operations | `hooks` (`Hooks`) · `revisions` (`Revisions`) · `web` (`WebSources`) · `topic_ops` (`TopicManager`) · `answering` (`Answerer`) · `ingestion` (`Ingestor`, `RunRecord`) · `importer` (`Importer`) · `evaluation` (`Evaluator`) · `inbox` (`Inbox`) · `outputs` (`Outputs`) · `retraction` (`Retractor`) · `web_research` (`Researcher`) · `deep` (`DeepResearcher`) · `linting` (`Linter`) |
| Interfaces | `mcp` (`MCPWiki`) · `scaffold` (`init_vault`) · `server` (HTTP API, `Threads`) · `cli` |

**Services.** Each operation area is a class derived from `VaultService`, which holds one vault. Get them from the vault: `vault.ingestor.ingest(path)`, `vault.answerer.query(q)`, `vault.linter.lint(fix=True)`, `vault.researcher.research(q)`, `vault.topic_manager.rename_topic(a, b)`, `vault.outputs.make_output(…)`, `vault.usage.budget_status()`. They are cheap, stateless objects (the state is on disk), so a property builds a new one each time. Every method also exists as a module-level function taking the vault first (`ingest(vault, path)`); that function builds the service and calls the method.

```mermaid
flowchart TB
  subgraph Interfaces
    cli["cli"]
    http["server: HTTP handler<br/>/api/*, host + CSRF guard"]
    mcp["mcp: read-only MCP"]
    ui["viewer + clipper JS<br/>(wisewiki/viewer/)"]
  end
  subgraph Services["Services (vault.&lt;name&gt;)"]
    ingest["Ingestor"]
    query["Answerer"]
    lint["Linter"]
    research["Researcher · DeepResearcher"]
    capture["WebSources · Importer · Inbox"]
    topics["TopicManager · Retractor"]
    more["Outputs · Relations · Timeline · Evaluator · Hooks · Settings · Usage"]
  end
  subgraph Core
    vault["Vault<br/>one notebook"]
    library["Library<br/>notebook list, shared state"]
    router["Router<br/>mode · auto · private · budget"]
    llm["LLM client<br/>Ollama · OpenAI · Anthropic"]
    meter["Meter<br/>tokens · cost ledger"]
    idx["SearchIndex · index · log · topic hubs"]
  end
  Interfaces --> Services --> Core
```

| HTTP endpoint | Method | Purpose |
|---|---|---|
| `/` , `/clip` | GET | viewer and clip window |
| `/api/tree` | GET | file list with page type and summary, plus the notebook name |
| `/api/file?path=` | GET / PUT | read a file / save a `.md` page |
| `/api/graph` | GET | nodes (type, topics, raw, url) and links |
| `/api/search?q=` | GET | full-text search over wiki and raw |
| `/api/topics` | GET | topic → page count |
| `/api/topic-plan?topic=` | GET | dry run of deleting a topic |
| `/api/topics` | POST | `{action: rename · untag · delete · move, topic, …}` (move → job) |
| `/api/trash` | GET / POST | list · `{action: restore · empty, id}` |
| `/api/notebooks` | GET / POST | list · `{action: create · use · rename · remove}` |
| `/api/status` | GET | local LLM, providers and keys, mode, routing, budgets, pending sources |
| `/api/models?provider=` | GET | models a provider offers |
| `/api/config` | POST | change allowed settings (mode, routing, models, budgets, prices, private topics) |
| `/api/secret` | POST | store or remove an API key |
| `/api/test` | POST | tiny real call to a provider (metered) |
| `/api/providers` | GET | configured providers and the templates to add more |
| `/api/providers` | POST | `add` (from a template), `update`, `remove` (routes fall back to local), `use-local` (make a local provider the default) |
| `/api/proposals` | GET | typed-link proposals (`?status=queued` by default; `all` for every decision) |
| `/api/proposals` | POST | `accept` / `reject` one (`run`, `idx`) or many (`items`). Accepting checks the link again first |
| `/api/timeline` | GET | every dated event (`?topic=` to narrow): date, what, pages, sources, topics |
| `/api/refresh` | POST | `{path, ingest}`: re-fetch a web source, keep the old text as a revision (chat job) |
| `/api/import` | POST | `{kind: git\|sitemap\|wayback, target, path, glob, rev, match, limit, from, to, topic, ingest}` (chat job) |
| `/api/revisions` | GET | `?path=`: earlier versions of a raw source |
| `/api/eval` | GET / POST | test set and last runs / `{action: add, q, expect}` · `{action: remove, q}` · `{action: run, answer}` (chat job) |
| `/api/inbox` | GET / POST | files waiting in `inbox/` / move them into `raw/` and ingest them (chat job) |
| `/api/retract` | POST | `{source, apply}`: plan, or retract as one undoable run (`GET /api/retract-plan?source=` for the plan) |
| `/api/hooks` | GET | hook scripts and whether each is enabled (enabling is CLI-only) |
| `/api/resolve-ref` | GET | `?ref=nb:slug/Title` → the notebook and path of a cross-notebook link |
| `/api/output` | POST | `{kind, subject, topic, rebuild}`: build or rebuild an output from the wiki's pages (chat job) |
| `/api/job-stop` | POST | `{job}`: ask a stoppable job (deep research) to stop after the round in progress |
| `/api/research` | POST | `{query, n?, topic?, provider?, thread}`: a chat job that searches and saves sources into `raw/web/` (never writes pages) |
| `/api/lint-fix` | POST | apply lint fixes from the last report: `ids: "auto"` or a list of finding ids; runs as one undoable run |
| `/api/threads` | GET | chat history of the active notebook (newest first, with running/failed state) |
| `/api/thread?id=` | GET | one chat: every item with its input, status, result, log and timings |
| `/api/threads` | POST | `new`, `rename`, `delete`, `save-answer` (file an earlier answer as a page) |
| `/api/query`, `/api/ingest`, `/api/lint` | POST | also take `"thread": "<id>" \| "new"` to record the run as a chat item |
| `/api/usage?period=` · `/api/usage.csv` | GET | usage summary · CSV export |
| `/api/version` | GET | change token for live refresh |
| `/api/ingest` | POST | `{paths, urls, all, topic, provider}` → job |
| `/api/query` | POST | `{question, save, topic, provider}` → job |
| `/api/lint` | POST | `{fix, llm, provider}` → job |
| `/api/clip` | POST | save a clip, optionally ingest → job |
| `/api/upload`, `/api/new` | POST | add a raw file / create an empty page |
| `/api/job?id=` | GET | job status and log lines |

Every POST and PUT must be `application/json` and must not carry a foreign `Origin` (see §9).

## 3. Ingest pipeline

```mermaid
sequenceDiagram
  autonumber
  participant U as You / CLI / UI
  participant E as Engine
  participant M as Local LLM
  participant V as Vault
  U->>E: ingest(file or URL, topic?)
  E->>V: copy/snapshot into raw/ (immutable)
  opt source > 24,000 chars
    E->>M: condense each chunk to dense notes
  end
  E->>M: plan pages (schema + index + source) → JSON
  loop each planned page (≤ 8)
    E->>V: read current page (if any)
    E->>M: write/merge page with [[links]]
    E->>V: write page#59; code adds Sources links, merges sources/topics
  end
  E->>M: write source summary page
  E->>V: rebuild topic hub, index.md#59; append log.md
```

## 4. Web clipper

```mermaid
sequenceDiagram
  participant P as Any web page
  participant W as Clip window (127.0.0.1/clip)
  participant S as WiseWiki server
  participant M as Local LLM
  P->>W: window.open + postMessage(rendered HTML, selection)
  W->>W: pick main content, HTML → markdown, you edit title/topic/notes
  W->>S: POST /api/clip (only when you click Save)
  S->>S: same URL already in this notebook? update that snapshot : write raw/web/<title>.md
  S->>M: ingest job (same pipeline as above)
  W->>S: poll /api/job
  Note over W,S: if the site blocks postMessage → "Fetch URL instead" (server-side fetch)
```

**Re-clipping.** URLs are compared in a normal form: lower-case host without `www.`, no `#fragment`, no tracking parameters (`utm_*`, `fbclid`, `gclid`…), no trailing slash. If this notebook already has a snapshot of the page, the clip **overwrites that file**. The first clip date, topic, tags and private flag are kept, and an `updated` date is added. The ingest that follows reuses the existing source page instead of creating a second one. Server-side URL ingests (`fetch_url`) reuse an existing snapshot the same way. Snapshots are per notebook: the same page clipped into two notebooks gives two independent copies, each in its own graph.

## 4b. Readers and OCR

`read_source(path, vault, log, private)` turns any source into plain text before the ingest pipeline runs:

```mermaid
flowchart LR
  F["source file"] --> X{"extension"}
  X -- "md txt csv json …" --> T["as-is"]
  X -- html --> H["html_to_text"]
  X -- "docx pptx xlsx epub" --> Z["zipfile + XML<br/>(member size capped)"]
  X -- pdf --> P["pypdf text layer"]
  P -- "pages with no text" --> O
  X -- "png jpg tif …" --> O{"OCR engine"}
  O -- installed --> TS["tesseract CLI<br/>(page rendered by pdftoppm)"]
  O -- "else ocr_provider" --> V["vision model via LLM.chat(images=…)<br/>metered; never cloud for private sources"]
  classDef io fill:#dbeafe,stroke:#2563eb,color:#1f2937
  classDef ocr fill:#ede9fe,stroke:#7c3aed,color:#1f2937
  class T,H,Z,P io
  class TS,V,O ocr
```

`LLM.chat` accepts images for all three API formats: Ollama `images`, OpenAI `image_url` data URLs and Anthropic `image` blocks.

## 4c. Search index

`SearchIndex(vault)` keeps two tables in `<notebook>/.wisewiki/search.db`:
- `docs`: path, mtime, size, kind (page/raw), title and topics, used for incremental sync and topic filters.
- `fts`: an FTS5 table over title, summary, topics and body, tokenized with `porter unicode61`, ranked by `bm25` with weights 10 / 4 / 3 / 1.

A third table, `vec(path, mtime, model, v)`, holds one normalised float32 embedding per page when `embed_model` is set:
- `sync_vectors()` embeds new or changed pages in batches of 32, skips private pages for a cloud embedder, and meters cloud calls.
- `semantic(q)` embeds the question and ranks pages by cosine similarity, in plain Python.
- `keyword_hits` merges the BM25 and semantic rankings with Reciprocal Rank Fusion (`rrf`, k = 60), keeps the top semantic matches in the result, and falls back to BM25 alone if the embedding call fails.

`sync()` stats every file and re-reads only those whose size or time changed, and deletes rows for files that are gone. A per-database lock serialises server threads. If FTS5 isn't available or `search_index` is off, `keyword_hits` falls back to the original in-memory scan.

Who uses it:
- `keyword_hits`: OR query, used for page selection.
- `relevant_index`: the trimmed catalog for big notebooks.
- `/api/search`: AND plus a prefix match on the last word, with snippets.
- The `search` and `reindex` commands.

## 4f. Typed relationships

```mermaid
flowchart LR
  W["_ingest(): pages written"] --> P["propose_relations()<br/>LLM step 'relate' → JSON"]
  P --> C{"check_proposal()<br/>pages exist · type allowed<br/>not self · in scope · not duplicate"}
  C -- invalid --> X["status invalid + why"]
  C -- "auto and high/medium" --> A["apply_relation()<br/>FROM page frontmatter: relations"]
  C -- "low, or review mode" --> Q["status queued"]
  Q -- "accept (checked again)" --> A
  Q -- reject --> R["status rejected"]
  X & A & Q & R --> F[".wisewiki/proposals/&lt;run&gt;.json"]
  classDef code fill:#dbeafe,stroke:#2563eb,color:#1f2937
  classDef llm fill:#ede9fe,stroke:#7c3aed,color:#1f2937
  classDef disk fill:#ccfbf1,stroke:#0d9488,color:#1f2937
  class W,C,A,X,Q,R code
  class P llm
  class F disk
```

Details:
- **Storage:** relationships are stored as a JSON list in the FROM page's frontmatter (`relations`), so the existing frontmatter reader handles them and they survive later rewrites of the page. `apply_relation` goes through `Vault.write_page`, so the run recorder snapshots the page and undo covers links. `undo_run` marks the run's proposals `undone` or `dropped`.
- **Who reads them:**
  - `graph()` emits typed edges (`type`, `confidence`, `evidence`) and drops the plain wikilink edge for the same pair.
  - `catalog_records()` adds `relations` to `index.jsonl`.
  - `verify_ingest` checks every relation on the pages a run touched.
  - `lint()` reports links whose type was removed from the list or whose target is gone.
- **Scope of the proposal step:** the model is offered the source, the pages it touched, and up to 15 neighbouring pages from `keyword_hits`. That's the graph-neighbourhood idea, without a graph database.

## 4m. Source revisions, bulk import and MCP

- **Revisions:** `REV_DIR = "_revisions"` under `raw/`. `keep_revision(vault, path)` copies the current file to `raw/_revisions/<rel>/<YYYYmmdd-HHMMSS>-<sha8>.<ext>` before it's replaced. `_content_key` hashes the text without frontmatter and Captured/Clipped lines, so `save_clip` makes no revision when nothing changed. `pending_raws`, the search index and inbox dedupe skip `_revisions`.
- **Refresh:** `refresh_source(vault, path, ingest)` re-fetches `source_url` with `fetch_url(fresh=True, subdir="_incoming")`, compares with difflib (added, removed, similarity), keeps a revision, writes the new text with `revision` / `supersedes`, and can re-ingest as an undoable run.
- **Import:** `import_sources(vault, kind, …)` runs `_import_checks` before and after.
  - `_git_files`: shallow clone or local folder; `git ls-files -s` gives the blobs; files go to `raw/git/<repo>/<rel>` with `source_repo`, `source_path`, `source_commit`, `source_blob`, `import_run`.
  - `_sitemap_urls`: follows sitemap indexes; `_wayback_snapshots`: CDX at `wayback_url`, `collapse=digest`, evenly spread.
  - Web pages go through `_save_hit` in a thread pool; a manifest lands in `.wisewiki/imports/<run>.json`.
- **MCP:** `MCPWiki` answers JSON-RPC over stdio (`initialize`, `tools/list`, `tools/call`, `ping`), negotiating one of `MCP_VERSIONS`. Every tool has `readOnlyHint`; results are text content. Private pages are filtered unless `include_private`; `ask_wiki` and `list_notebooks` exist only with their flags. Logs go to stderr so stdout stays protocol-only.

## 4l. Graph-aware retrieval, usage and eval

- **`link_graph(vault)`:** a weighted adjacency map between content pages, built from typed relations (both directions; reverse links at 0.8×), wikilinks and backlinks. It's cached until `index.jsonl` changes.
- **`graph_expand(vault, ranked, n, topic, explain)`:**
  - seeds are the top `max(3, n/2)` search hits;
  - each neighbour scores `weight / seed rank`, summed over seeds;
  - the scores merge with the ranking by weighted RRF (`graph_weight`);
  - the top `max(2, n/3)` hits stay pinned;
  - `explain` gets the reason for each added page.
- **Retrieval layers:** `keyword_hits = _search_hits` (BM25 + embeddings, special pages removed) followed by `graph_expand`. `graph=False` gives the plain ranking, which `relevant_index` and the planner's seeds use.
- **Planner context:** `neighbourhood_text` prepends the closest pages and their links to the planner's catalogue (for wikis of 15+ pages).
- **Usage:** `query()` resolves the answer's links to existing pages (`cited`) and compares them with the pages it was given (`cited_unread`). `record_page_usage` appends to `.wisewiki/page-usage.jsonl`; eval runs pass `record=False`. `page_usage()` feeds lint ("never used", "Most used pages"), `graph()` (node `used`, `cited_n`) and `/api/status`.
- **Eval:**
  - **Test set:** `eval_set`, `eval_add` and `eval_remove` manage `.wisewiki/eval.jsonl`; expected pages must exist.
  - **`run_eval(vault, k, answer)`:** scores `hit` / `recall` / `mrr` from `keyword_hits`; with `answer`, also `read_recall` / `cited_ok` via `query(record=False)`.
  - **Saving:** each run writes `.wisewiki/eval-runs/<id>.json` with the settings, deltas and per-question changes.

## 4k. Inbox, hooks, archive, retract, cross-notebook

- **Inbox:** `process_inbox` waits for files to settle, cleans names (`clean_filename`), moves them under `RAW_WRITE_LOCK`, and dedupes by size then sha256 against `raw/`. `inbox_and_ingest` then ingests each file as its own `RunRecord`. `auto_ingest_loop` checks every non-archived notebook's inbox before falling back to pending `raw/` files.
- **Hooks:**
  - `hook_scripts` matches file names to `HOOK_EVENTS`.
  - Trust lives outside the notebook in `<library>/hooks-trust.json` (`{vault path: {script: sha256}}`), set only by `hooks_set` from the CLI.
  - `run_hooks` passes the payload on stdin and the environment, with a timeout, and logs to `.wisewiki/hooks.log`.
  - `_post_hook` wraps it so hooks never raise.
  - `pre-ingest` runs in `_ingest` before `read_source`: a non-zero exit refuses the file, and `{"text"}` on stdout replaces the source's text.
- **Archive:** `Library.archive(key, on)` sets an `archived` date in `notebooks.json`. `use()` refuses archived notebooks, and `listing()` reports `archived` and the inbox count.
- **Retract:** `retract(vault, source, apply)` builds the plan (remove, strip, mentions, outputs).
  - Applying it runs under `RunRecord(op="retract")`, calling `touch()` before every change or deletion, including the raw file. `undo_run` restores deleted files from their snapshots.
  - Footnotes are stripped by `drop_citations`.
- **Cross-notebook references:**
  - **Format:** a cross-notebook reference is written `nb:slug/Title`.
  - **Parsing:** `links_in()` skips them, so lint, the graph and the index never see them as broken; `nb_links()` and `resolve_ref()` handle them.
  - **Picking pages:** `make_output(from_notebooks=…)` picks pages per notebook with `_cross_pages`.
  - **Routing:** the strictest `profile` among the involved notebooks (`PROFILE_STRICTNESS`) is used, and each notebook's private pages are filtered for cloud calls.
  - **Freshness:** fingerprints are stored per reference, so `stale_outputs` works across notebooks.

## 4j. Outputs

- **`make_output(vault, kind, subject, topic, rebuild)`:**
  - **Kinds and prompts:** `OUTPUT_KINDS` defines the kinds and their formats; `OUTPUT_PROMPT` is the shared grounding rule.
  - **Picking pages:** `_output_pages` takes a topic's pages, or the compared items plus the `select` step plus keyword hits. It never picks topic hubs or outputs.
  - **Writing:** the text comes from the `write` routing step, and private pages are left out of cloud calls.
  - **Checking:** `check_output` checks links, scope, grounding (`_claim_lines`), comparison columns and study-guide questions. `_shape_glossary` and `_shape_slides` restructure by code.
  - **Saving:** `Vault.write_page` under `RunRecord(op="output")` writes type `output` into `wiki/outputs/`.
  - **Timelines:** built from `all_events` with no model call.
- **Freshness:** `.wisewiki/outputs.json` maps each output to `{kind, subject, topic, from: {page: sha256}}`. `stale_outputs()` compares fingerprints; it feeds lint ("output out of date", REVIEW) and `graph()` (node `outdated`).
- **Viewer:** an output banner with a rebuild button; slides (`marp: true`) render as a grid with a full-screen Present overlay.

## 4i. Image descriptions and timeline

```mermaid
flowchart LR
  subgraph Read["read_source()"]
    R["read_docx / read_pptx / read_pdf / read_epub / image"] -- "each image" --> D{"Describer.describe()<br/>size · repeat · cap · cache"}
    D -- new --> V["vision_provider<br/>DESCRIBE_PROMPT"]
    V --> C[("vision-cache.json")]
    D --> F["> [!figure] callout in the text"]
  end
  F --> W["write step<br/>## Timeline bullets"]
  W --> N["normalize_timeline()<br/>ISO dates · drop impossible · sort · cite"]
  N --> PG[("page.md")]
  PG --> AE["all_events()"]
  AE --> TL[("wiki/timeline.md")]
  AE --> HUB[("topic hub ## Timeline")]
  AE --> API["/api/timeline → ⏱ view"]
  classDef code fill:#dbeafe,stroke:#2563eb,color:#1f2937
  classDef llm fill:#ede9fe,stroke:#7c3aed,color:#1f2937
  classDef disk fill:#ccfbf1,stroke:#0d9488,color:#1f2937
  class R,D,F,N,AE,API code
  class V,W llm
  class C,PG,TL,HUB disk
```

- **`Describer`** is one per source file and is passed into the readers. Office readers find pictures by their `a:blip r:embed` relationship (`_blip_images`), so a description sits where the image is. The PDF reader uses `pypdf` `page.images` on pages with a text layer. `_img_size` reads PNG, GIF and JPEG headers without an imaging library. A repeat in one file (`seen`) is skipped; the cache key is `provider:model:sha256`.
- **The timeline's source of truth is the page's `## Timeline` section.** The plan proposed a frontmatter `events` list. A second copy would drift from hand edits, so code derives events from the section every time:
  - `page_events` parses the section; `parse_event_date` handles ISO, slash, "Month YYYY", "D Month YYYY" and "Month D, YYYY", and checks the date is real and between year 1 and 30 years from now;
  - `normalize_timeline` runs in `_ingest` before `normalize_citations`;
  - `all_events` merges events by (date, normalized text);
  - `write_timeline` runs inside `rebuild_index`, and only rewrites when something changed;
  - `bad_event_lines` feeds lint.

## 4h. Research

```mermaid
flowchart LR
  Q["/research topic"] --> S0["snapshot raw/ + wiki hashes"]
  S0 --> WS["web_search()<br/>SearXNG · Brave · Tavily"]
  WS -- "metered: usage.jsonl" --> M[("Meter")]
  WS --> F{"filter<br/>block / allow lists<br/>already saved?"}
  F -- new --> FU["fetch_url(extra_meta=provenance)"]
  FU --> TH{"too thin?"}
  TH -- yes --> DEL["delete snapshot · report"]
  TH -- no --> SV[("raw/web/*.md|pdf")]
  SV --> CHK["before/after checks<br/>reported ⊆ new · nothing else new<br/>no raw changed · wiki untouched"]
  CHK --> REC[(".wisewiki/research/&lt;run&gt;.json · log.md")]
  REC --> BTN["card: ＋ Ingest these N → /api/ingest"]
  classDef code fill:#dbeafe,stroke:#2563eb,color:#1f2937
  classDef disk fill:#ccfbf1,stroke:#0d9488,color:#1f2937
  classDef ext fill:#fef3c7,stroke:#d97706,color:#1f2937
  class Q,S0,F,FU,TH,DEL,CHK,BTN code
  class SV,REC,M disk
  class WS ext
```

- **`web_search(vault, query, n, provider)`** makes one HTTP request and returns `[{rank, title, url, snippet}]`:
  - SearXNG: `GET {searxng_url}/search?format=json`.
  - Brave: `GET …/res/v1/web/search` with the `X-Subscription-Token` header.
  - Tavily: `POST /search` with `Authorization: Bearer`.
  - Every request writes a `Meter` record: `op = "research"`, `task = "search"`, `cloud = provider != searxng`, and `usd` from `search_prices`, which is 0 on failure.
  - Paid providers refuse to run when the monthly budget is used up.
  - `brave_url` and `tavily_url` can be overridden in `wisewiki.json` (the tests use this).
- **`research(vault, query, n, topic, provider)`** asks for about twice the needed results, then works through them until `n` new sources are saved. It reuses `fetch_url` and `find_snapshot`, so dedupe and the snapshot format match pasted links. Provenance goes into the snapshot's frontmatter.
- **The research boundary:** `research()` never calls `Vault.write_page`. A check compares the hashes of all wiki pages before and after; only `log.md` changes. The before/after state of `raw/` (`_raw_state`: size + sha256) proves what was saved.
- **`deep_research()`** works in rounds; the run's state is saved to `.wisewiki/research/<run>.json` after every step.
  - **Round 1** is planned by `DEEP_PLAN_PROMPT` (the `plan` routing step). It has angles from `RESEARCH_ANGLES` and `DEEP_ANGLES`, or sub-questions for a question.
  - **Later rounds** are planned by `DEEP_GAP_PROMPT` at the start of the round. Because planning happens there, a resumed run continues correctly.
  - **Searches** run on a `ThreadPoolExecutor` (`deep_workers`), gated by a per-engine `Semaphore` (`search_concurrency`).
  - **Candidates** alternate by angle, then by query, so every angle is represented. `_prefilter_hit` applies the domain lists, `_on_topic` checks for topic words in the title and snippet, and `_save_hit` fetches.
  - **File writes in parallel:** `fetch_url` picks the file name and writes under `RAW_WRITE_LOCK`, so two pages with the same title can't collide.
  - **Spend:** `_run_spend` sums the `Meter` records of this run's search requests and model calls, and is checked every round.
  - **Stopping:** a stop `Event` (`JOB_STOPS`, `POST /api/job-stop`) is honoured between rounds.
  - **Compile:** `--compile` takes `WRITE_LOCK` for each `ingest()` and for the synthesis `query(save=True)`. Deep jobs are started with `start_job(…, lock=False)`.
- **Thesis mode** is `deep_research(thesis=True)`.
  - **Angles:** `THESIS_ANGLES` (supporting, opposing, mechanistic, meta, adjacent). `THESIS_PLAN_PROMPT` also returns variables, predictions and falsification criteria, kept in `st["thesis_plan"]`.
  - **Classification:** after each round's fetches, `_classify_evidence` (the `condense` routing step) rates every new source for stance, strength, kind and finding.
  - **Weaker side:** `evidence_balance` tallies the evidence, and `THESIS_GAP_PROMPT` is told which side is weaker.
  - **Verdict:** `THESIS_VERDICT_PROMPT` runs on the `answer` step, and `check_verdict(verdict, balance)` overrides the model when the verdict contradicts the tally or there are fewer than 3 relevant sources.
  - **Page:** `write_thesis_page` writes the analysis page under its own `RunRecord(op="thesis")`, so it's undoable, then updates the topic hub and the index.
  - **Confidence:** `page_confidence` returns `None` for pages with a `verdict`.
- **`search_status(vault)`** reports provider, readiness and the reason it isn't ready. The Models panel and `/api/status` use it.

## 4g. Citations, confidence and lint

```mermaid
flowchart LR
  WR["write step<br/>paragraphs end in [^n]"] --> N["normalize_citations()<br/>renumber · merge · drop unused"]
  N --> PG[("page.md<br/>footnotes = [[Source]]")]
  PG --> CS["citation_stats()<br/>claims · cited · coverage"]
  PG --> PC["page_confidence()<br/>sources · contradicted · stale"]
  CS & PC --> CAT[("index.jsonl · graph() · answer prompt")]
  PG --> LF["lint_findings()<br/>severity × AUTO/SUGGEST/REVIEW"]
  LF --> REP[("lint report.md · .wisewiki/lint.json")]
  REP -- "Apply / Accept / lint --fix" --> AF["apply_lint_fixes()<br/>inside a RunRecord"]
  AF --> PG
  classDef code fill:#dbeafe,stroke:#2563eb,color:#1f2937
  classDef llm fill:#ede9fe,stroke:#7c3aed,color:#1f2937
  classDef disk fill:#ccfbf1,stroke:#0d9488,color:#1f2937
  class N,CS,PC,LF,AF code
  class WR llm
  class PG,CAT,REP disk
```

- **Citations:**
  - `FN_DEF` and `FN_REF` match markdown footnotes.
  - `normalize_citations` runs after every write, right after the code-owned `## Sources` section is appended. `drop_citations` runs when a topic's sources are deleted.
  - A *claim* for `citation_stats` is a paragraph or bullet of 12+ words outside Sources, Related pages and Pages consulted, and not a quote, table or code.
- **Confidence:** `page_confidence(meta, body, contradicted, stale_days)` returns `(level, why)`, or `None` for source, topic and stub pages. `contradicted_titles()` collects the targets of `contradicts` links; a contradiction callout on the page counts too. Users of it:
  - `catalog_records()`;
  - `graph()` (node `confidence`, `confidence_why`, `citations`);
  - `query()` (page headers in the prompt, and `confidence` in the result).
- **Lint:**
  - `lint_findings()` returns `{id, check, severity, fix, page, detail, action}`. `action` is the machine-applicable fix: `stub`, `drop-relation`, `drop-source`, `fix-citations`, `set-summary`, `rebuild-catalog` or `ingest-pending`.
  - `lint()` writes both reports and never modifies pages unless `fix=True`.
  - `apply_lint_fixes(vault, "auto" | [ids])` reads the last `lint.json`, applies through `Vault.write_page` under a `RunRecord` (`op = "lint-fix"`), and returns the run id for undo.
  - `POST /api/lint-fix {ids, thread, item}` also records `applied_ids` and `fix_runs` on the chat card.

## 4e. Run records, checks and undo

```mermaid
flowchart LR
  I["ingest()"] --> R["RunRecord<br/>vault.recorder = run"]
  R --> C["_ingest(): plan, write pages"]
  C -- "every Vault.write_page" --> S["touch(path): snapshot old content<br/>(or note it is new)"]
  C --> V["verify_ingest(): 7 checks by code"]
  V --> J[".wisewiki/runs/&lt;id&gt;.json<br/>pages, hashes, result, checks"]
  J --> U["undo_run(): restore snapshots,<br/>remove created pages, rebuild"]
  classDef code fill:#dbeafe,stroke:#2563eb,color:#1f2937
  classDef disk fill:#ccfbf1,stroke:#0d9488,color:#1f2937
  class I,R,C,S,V,U code
  class J disk
```

How it works:
- **Recording:** `ingest()` wraps the pipeline (`_ingest`) in a `RunRecord`. While it runs, `Vault.write_page` calls `recorder.touch(path)` before writing, which copies the page's old content into `.wisewiki/runs/<id>/` once per page. Index and log pages are skipped.
- **Checking:** afterwards, `verify_ingest` checks everything from the files on disk: the raw file, the source page with its `raw` field, every planned page, frontmatter, provenance, unresolved links (a warning) and both catalogues. The record is saved with status `checked` or `failed-checks`. A run that fails part-way is saved as `error`, so it can still be undone.
- **Undoing:** `undo_run` compares each page's current hash with the hash recorded after the run. Any difference counts as a conflict and stops the undo unless forced. Otherwise it restores snapshots, deletes pages the run created, copies whatever it overwrites to `before-undo/`, rebuilds the topic hubs and catalogues, logs the undo, and marks the run `undone`.
- **Catalogue:** `Vault.write_catalog()` writes `wiki/index.jsonl` on every `rebuild_index()`.
- **Endpoints:** `GET /api/runs`, `GET /api/runs?id=`, and `POST /api/runs {action: "undo", id, force, thread}`. Passing `thread` marks the chat card as undone.

## 4d. Chat threads

`Threads(vault)` stores each chat as `<notebook>/.wisewiki/threads/<id>.json`: `{id, title, created, updated, items: [...]}`. Each item has:
- what it was: `kind` (`ask`, `ingest` or `lint`) and its `input`;
- how it is going: `status` (`running`, `done`, `error` or `interrupted`) and its `job` id;
- timings: `started` and `finished`;
- the outcome: `result`, `error`, and the last 400 log lines.

```mermaid
sequenceDiagram
  participant V as Viewer (chat)
  participant S as Server
  participant T as threads/<id>.json
  participant J as Job thread
  V->>S: POST /api/query {question, thread: "new" | id}
  S->>T: create thread / append item (status running)
  S->>J: start_job(fn, on_finish = Threads.finish)
  S-->>V: {job, thread, item}
  loop every ~1 s while running
    V->>S: GET /api/job?id=…  (live log → steps)
  end
  J->>T: on_finish: status, result, error, log
  V->>S: GET /api/thread?id=…  → result card
```

Details:
- **Follow-ups:** `Threads.context()` passes the last three questions and answers of the chat to `query(context=…)`. They go into the select and answer prompts only, and the saved page keeps the question as asked.
- **Interrupted runs:** an item still marked running whose job this server process doesn't know is reported as `interrupted` (the server restarted).
- **What creates chats:** clips start a chat of their own. Calls without `thread` (the CLI, scripts, `serve --auto`) leave no chat, only the `log.md` entry.

## 5. Data model

There's no database. Records are markdown files, and relationships are frontmatter properties or `[[wikilinks]]`.

```mermaid
erDiagram
  NOTEBOOK ||--o{ RAW_FILE : holds
  NOTEBOOK ||--o{ WIKI_PAGE : holds
  NOTEBOOK ||--o{ TRASH_ITEM : holds
  USAGE_RECORD }o--|| NOTEBOOK : "made in"
  RAW_FILE ||--|| SOURCE_PAGE : "compiled into"
  SOURCE_PAGE ||--o{ WIKI_PAGE : feeds
  WIKI_PAGE }o--o{ WIKI_PAGE : wikilinks
  TOPIC_HUB ||--o{ WIKI_PAGE : groups
  ANALYSIS }o--o{ WIKI_PAGE : cites
  RAW_FILE {
    string path "raw/ or raw/web/"
    string source_url
    string topic
  }
  SOURCE_PAGE {
    string title
    string raw
    string url
    list topics
  }
  WIKI_PAGE {
    string title
    string type "entity | concept"
    string summary
    list sources
    list topics
  }
  TOPIC_HUB {
    string topic
  }
  ANALYSIS {
    string question
    list sources
  }
  NOTEBOOK {
    string slug
    string name
    string path
    string mode "wisewiki.json profile"
  }
  USAGE_RECORD {
    datetime ts
    string run
    string task
    string provider
    int in_tokens
    int out_tokens
    float usd
  }
  TRASH_ITEM {
    string id
    list files
    list edited "originals of changed pages"
  }
```

Pages may carry `private: true` (set on everything a private source produces). Private pages are kept out of anything sent to a cloud model.

## 6. Model routing (local + cloud)

Every LLM call goes through a `Router` that names its task: `condense`, `plan`, `write`, `source`, `select`, `answer` or `lint`.

```mermaid
flowchart LR
  T["step + content size<br/>+ source/topic"] --> P{"private?"}
  P -- yes --> LOC["local model"]
  P -- no --> O{"per-run choice?<br/>--llm / Model menu"}
  O -- "provider" --> CH["[that provider, local]"]
  O -- "mode" --> M["that mode's route"]
  O -- no --> M2["active mode's route<br/>local · auto · hybrid · cloud · custom"]
  M --> R["route: name · auto:name · [chain]"]
  M2 --> R
  R --> A{"auto: content ><br/>local window?"}
  A -- no --> LOC
  A -- yes / plain name --> CH
  CH --> K{"key set? under<br/>spend cap?"}
  K -- no --> NEXT["next in chain → … → local"]
  K -- yes --> CALL["call provider"]
  CALL -- error --> NEXT
```

| Mode | condense | plan | write | source | select | answer | lint |
|---|---|---|---|---|---|---|---|
| local | local | local | local | local | local | local | local |
| auto | local | auto:C | auto:C | auto:C | local | auto:C | auto:C |
| hybrid | local | C | C | local | local | C | C |
| cloud | C | C | C | C | C | C | C |
| custom | `routing` in wisewiki.json |||||||

C is `cloud_provider` (default `claude`). Settings are changed through `POST /api/config` (allowed keys only), keys through `POST /api/secret` (written to the shared `<library>/.secrets.json` with mode 600), model lists through `GET /api/models?provider=`, and connection checks through `POST /api/test`.

**Managing providers.** `PROVIDER_TEMPLATES` holds ready-made settings for local servers (Ollama, LM Studio, llama.cpp, vLLM, Jan, LocalAI) and cloud APIs (Claude, OpenAI, Grok, Gemini, Mistral, Groq, OpenRouter, DeepSeek), plus `custom` for any OpenAI-compatible URL. `add_provider`, `update_provider`, `remove_provider` and `use_local_provider` edit `wisewiki.json`:
- `providers.<name>` holds each added provider, or only the overrides for a built-in one.
- `removed_providers` hides built-in providers you removed.
- `local_provider` names the provider the top-level `backend` / `base_url` / `model` (the `local` provider) currently mirror. Editing that provider keeps them in step. Switching saves the previous local server under its own name.
- Removing a provider strips it from `routing` and fallback chains. If it was `cloud_provider`, the next cloud provider takes over; with none left, `cloud_provider` is empty and Auto/Hybrid/Cloud route everything locally.

| Backend | Endpoint | Notes |
|---|---|---|
| `ollama` | `POST /api/chat` | sends `temperature` and `num_ctx`; `format: json` for planning |
| `openai` | `POST /v1/chat/completions` | OpenAI, xAI Grok, LM Studio, llama.cpp, vLLM. Cloud models get no `temperature` unless you set one |
| `anthropic` | `POST /v1/messages` | `anthropic-version: 2026-10-21`; that version removes `temperature`, so none is sent |

When a cloud model plans, answers or lints, private pages are removed from the index text and page excerpts it receives. A private page touched by a public source is rewritten by the local model. Token use and cost per provider are written to `log.md`.

## 7. Usage metering

```mermaid
flowchart LR
  C["LLM.chat()"] -->|"usage from response"| N["normalize<br/>in · out · cache · reasoning · exact $"]
  N --> P["price table<br/>(model prefix → $/1M)"]
  P --> L[(".wisewiki/usage.jsonl<br/>one line per call")]
  L --> S["usage_summary()<br/>by model · step · op · day · run"]
  S --> UI["📊 dashboard · `usage` CLI · CSV"]
  L --> B{"budget check<br/>before each cloud call"}
  B -- over --> LOC["route to local"]
  L --> SB{"search_block()<br/>before each paid search"}
  SB -- over --> STOP["SearchLimitError<br/>(deep research stops the run)"]
```

**Search limits.** `web_search` takes `SEARCH_LOCK`, calls `search_block(vault, name, cfg, extra=SEARCH_PENDING[name])` and reserves one search before the request; the reservation is released after the request is recorded. `search_block` refuses when a paid provider meets the daily or monthly budget, or when the next search would pass any of the provider's limits in `budget.search` (count + 1, or dollars + price). `search_usage(vault)` sums successful `task: "search"` records for today and this month per provider and reports each limit's use, `warn` (≥ `warn_at`) and `over`. `search_warnings` turns those into the research card's ⚠ line.

| Provider | Input | Output | Notes |
|---|---|---|---|
| Ollama | `prompt_eval_count` | `eval_count` | cost 0 |
| Anthropic | `input_tokens` (+ cache read/write) | `output_tokens` | thinking is inside output |
| OpenAI | `prompt_tokens − cached_tokens` (+ cached) | `completion_tokens` | reasoning is inside completion |
| xAI | as OpenAI | `completion_tokens + reasoning_tokens` | exact `cost_in_usd_ticks` used |

## 8. Notebooks, topics and trash

```mermaid
flowchart TB
  subgraph Library["Library home (WISEWIKI_HOME, default: the app folder)"]
    J["notebooks.json<br/>active · list · global budget"]
    K[".secrets.json<br/>API keys (shared)"]
    U[".wisewiki/usage.jsonl<br/>one ledger, notebook field"]
    subgraph NB1["vault/ (Main)"]
      R1["raw/ · wiki/ · AGENTS.md · wisewiki.json · .trash/"]
    end
    subgraph NB2["notebooks/ml-research/"]
      R2["raw/ · wiki/ · AGENTS.md · wisewiki.json · .trash/"]
    end
  end
```

- `Library` maps notebook → folder. `Vault(root, library, notebook)` reads keys from the library (then the vault), writes usage to the shared ledger, and takes budgets from `notebooks.json`. Model routing and the mode stay per notebook.
- The server keeps the active vault in a holder, so `POST /api/notebooks {action: use}` switches every endpoint at once. Jobs capture the vault they started in.
- Topic operations are deterministic code, with no LLM. `plan_topic_delete` computes what would happen. A page is deleted only if it is tagged with nothing but this topic and all its sources are being deleted (or it's an analysis). Everything else is untagged and cleaned.
- `to_trash` moves files to `.trash/<id>/` and saves a copy of every page it is about to edit in `_edited/`. `restore_trash` brings both back, so a restore fully reverses the change.
- `move_topic` copies the topic's raw files, then either copies its pages and tidies them for the new notebook (only that topic's tag, no links to sources that stayed behind) or re-ingests the sources there. A move (not a copy) ends with `delete_topic` in the source notebook.

## 9. Security model

- The server binds `127.0.0.1` only and rejects requests whose `Host` header isn't localhost, which guards against DNS rebinding.
- Every write (POST or PUT) must be `application/json`, which forces a CORS preflight the server never answers, and must not carry a foreign `Origin`. This blocks other websites from changing settings or keys (CSRF).
- File access is confined to the vault. Hidden paths are refused, and only `.md` files can be written.
- Vault files are served as plain text, never as HTML or SVG, so clipped content can't run script in the viewer.
- A website can open the clip window, but nothing is saved until you click **Save**.
- LLM calls to localhost bypass any system proxy. With all-local routing, the only outbound traffic is fetching a URL you asked for. Cloud routing is opt-in per task, and private topics are never sent.
- API keys come from environment variables or `.secrets.json` (shared at the library root, optionally overridden per notebook), which is git-ignored and refused by the viewer like every hidden file. They are never written to `wisewiki.json`.
