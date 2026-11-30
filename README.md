# WiseWiki

**A local-first, Karpathy-style knowledge base. An LLM writes and maintains an interlinked markdown wiki from your sources, organised into notebooks per domain, and you browse it in an Obsidian-like viewer.**

[![tests](https://github.com/your-username/wisewiki/actions/workflows/tests.yml/badge.svg)](https://github.com/your-username/wisewiki/actions/workflows/tests.yml)
![python](https://img.shields.io/badge/python-3.9%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

Local-first: no API keys and no vector database needed. It's a small Python package with no dependencies beyond the standard library, plus two HTML pages, and it runs on your laptop with [Ollama](https://ollama.com) or any OpenAI-compatible local server. When a task needs more horsepower, you can **optionally** route individual steps to **Claude, OpenAI or Grok**, while private topics stay on your machine.

![Graph view: pages colored by topic, with raw files and web pages as nodes](docs/images/graphview.png)

It implements Andrej Karpathy's [LLM Wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f). Retrieval-augmented chat re-derives answers from your documents on every question. Here the LLM **compiles** each source once into a summary, entity and concept pages, cross-links and an index, then keeps those pages current as new sources arrive.

> Obsidian is the IDE, the LLM is the programmer, the wiki is the codebase. (Karpathy)

📖 **Read the write-up:** [docs/blog-post.md](docs/blog-post.md) · 🏗️ **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · 📝 [CHANGELOG](CHANGELOG.md) · 🤝 [Contributing](CONTRIBUTING.md)

## Features

- **Ingest:** md, txt, html, csv, json, docx, pptx, xlsx, epub, pdf\*, URLs, and scanned PDFs or images through OCR. Each source becomes a summary page, entity and concept pages are created or updated, and everything is cross-linked with `[[wikilinks]]`.
- **Notebooks:** a separate wiki per domain (sources, pages, graph, schema and model mode), switched in one click. API keys, usage and budgets are shared.
- **Topics:** file sources under a topic. Every resulting page is tagged, and a hub page lists everything on that topic. You can rename, merge, untag, delete (to a restorable trash) or move a topic to another notebook.
- **Web clipper:** a bookmarklet that works like Obsidian Web Clipper. It saves the page as you see it, or just your selection, with a title, topic, tags and notes, and adds it to the wiki right away. Clipping a page again updates its snapshot and pages in place; each notebook keeps its own copy.
- **Local search index:** SQLite full-text search (BM25, stemming) over every page and text source. It picks the pages for each question and powers the viewer's search, so notebooks with thousands of pages still work. It's built into Python, so there's nothing to install.
- **Chat with history:** ask questions, add files or links, and run health checks from one chat per task.
  - **Progress:** each request shows its steps live while it runs.
  - **Results:** a card at the end shows the answer with citations, or the pages it created and updated, the models used and the cost.
  - **Follow-ups:** a follow-up question remembers the earlier questions and answers in the same chat.
  - **History:** every chat is kept per notebook, so you can see what was done, when, and how it ended. Any answer can be saved as a page later.
- **Lint:** finds broken links, orphan pages, thin pages and sources not yet ingested. It can create stub pages for broken links and ask the LLM to look for contradictions.
- **Obsidian-like viewer:** file tree, backlinks, outline, local and global graph, search, quick switcher (Ctrl/⌘+O), an editor, callouts, and light and dark themes. It refreshes as the LLM writes.
- **Graph of knowledge sources:** filter by topic, color by topic or page type, and show raw files and web pages as nodes.
- **Traceable claims:** code, not the model, keeps every page linked to the sources it came from. `raw/` is never modified.
- **Usage metering:** every call's tokens and cost go to a local record, with a 📊 dashboard, `usage` reports, CSV export, and daily/monthly budgets that move work to local at the limit.
- **Local ⇄ cloud in one click (optional):** Local, Auto, Hybrid and Cloud modes, a ⚙ Models panel (model lists, API keys, connection test, per-step routing), fallback chains and a spending cap. Private topics never leave your machine, and token use and cost are logged.
- **Works with your tools:** the vault is a normal Obsidian vault, and `AGENTS.md`/`CLAUDE.md` let coding agents maintain it too.

\* PDF needs `pip install pypdf`. Scanned pages and images need OCR: either [Tesseract](https://tesseract-ocr.github.io) (`brew install tesseract`, `apt install tesseract-ocr`, or the Windows installer) or a vision model set as `ocr_provider`. See [Reading files](#reading-files-and-ocr).

## Quick start

```bash
ollama pull llama3.1:8b                       # or any chat model
git clone https://github.com/your-username/wisewiki && cd wisewiki
python3 wisewiki.py status                     # checks the model is reachable
python3 wisewiki.py ingest --all               # compiles the bundled sample source
python3 wisewiki.py serve --auto               # opens http://127.0.0.1:8787
```

On Windows, use `python`, or double-click `run.bat`.

You can also run it as `python -m wisewiki <command>`, or `pip install .` to get a `wisewiki` command anywhere. An installed copy keeps its notebooks in `~/WiseWiki` (set `WISEWIKI_HOME` to use another folder); a checkout keeps them next to the code, as before.

**Using it from Python.** Every operation is a method on a service you get from a notebook:
```python
import wisewiki
vault = wisewiki.Library().vault()                 # the active notebook
vault.ingestor.ingest(vault.raw / "paper.pdf")
print(vault.answerer.query("What does the paper claim?")["answer"])
vault.linter.lint(fix=True)
```


## Usage

| You want to… | In the viewer | On the command line |
|---|---|---|
| Add files | **＋ Add knowledge** (top bar or sidebar), or drop files on the chat | `python3 wisewiki.py ingest paper.pdf notes.md` |
| Add a web page to a topic | paste the link into the chat (set **Topic**), or **✂ Clipper** | `python3 wisewiki.py ingest https://… --topic "ML"` |
| Check a web source for a newer version (the old one is kept) | **↻ Check for a newer version** on the raw page; earlier versions are listed above it | `python3 wisewiki.py refresh raw/web/page.md [--ingest]` |
| Import a Git repo, a sitemap or old versions from the Wayback Machine | `/import git https://github.com/org/repo --glob "*.md"` · `/import sitemap https://site --match /blog/` · `/import wayback https://site/page --limit 5` | `python3 wisewiki.py import git ./repo --path docs --ingest` · `import sitemap …` · `import wayback … --from 2019 --to 2024` |
| Let Claude Desktop, Claude Code or Cursor read this wiki | ⚙ Models → **Connect other AI tools** (copy the command or JSON) | `python3 wisewiki.py mcp [--allow-ask] [--include-private] [--all-notebooks]` |
| Check retrieval quality, before and after a settings change | **＋ Test question** under a good answer, then `/eval` (free) or `/eval --answer` | `python3 wisewiki.py eval add "question" --expect "Page A, Page B"` · `eval` · `eval --answer` |
| Drop files in to be added | put them in the notebook's `inbox/` folder; **📥 Add them** in the chat (or `serve --auto` does it) | `python3 wisewiki.py inbox` |
| A report across notebooks | `/report sleep and focus --from Health,ML --to Main` | `python3 wisewiki.py output report "sleep and focus" --from Health,ML --to Main` |
| Remove a source and what rests only on it | **🗑 Retract this source…** on its page (shows the plan first) | `python3 wisewiki.py retract "<source>"` then `--apply` |
| Archive a notebook | ⚙ Manage notebooks → **Archive** | `python3 wisewiki.py notebook archive "<name>"` · `restore` |
| Run your own scripts on events | — | `python3 wisewiki.py hooks` · `hooks enable` |
| Make a report, study guide, glossary, comparison, slides or timeline from your pages | `/report gut health` · `/study-guide …` · `/glossary …` · `/compare A vs B` · `/slides …` · `/timeline --topic T`; add `--topic T` to build from a topic | `python3 wisewiki.py output report "gut health" [--topic T]` · `--rebuild "<title>"` |
| Test a claim: evidence for and against, then a verdict | `/thesis fiber reduces inflammation via SCFAs` (add `--rounds 3`, `--min-time 30m`) | `python3 wisewiki.py research --thesis "fiber reduces inflammation via SCFAs"` |
| Research a topic deeply, in parallel rounds | `/research gut microbiome --deep --min-time 1h --compile --new-notebook "Gut"`; **⏹ Stop** any time | `python3 wisewiki.py research "gut microbiome" --deep --min-time 1h --compile --new-notebook` · `--resume <run>` |
| Find sources on a topic | type `/research graph-aware RAG` in the chat (add `-n 10` for more), then **＋ Ingest these N** | `python3 wisewiki.py research "graph-aware RAG" [-n 10] [--provider brave] [--ingest]` |
| Ask a question | **💬 Chat** (Ctrl/⌘+J): type and press Enter. Follow-ups stay in the same chat | `python3 wisewiki.py query "…" --save [--topic "ML"]` |
| See what was done | **💬 Chat** → the list of chats on the left (today, yesterday…) | `wiki/log.md` |
| Switch or create notebooks | **📓 Notebook** at the top of the sidebar | `python3 wisewiki.py notebooks`, `notebook new "ML" --use` |
| Health-check | **✓ Lint** (then **Apply** the automatic fixes) | `python3 wisewiki.py lint` · `lint --fix` · `lint --llm` |
| See the shape | **◉ Graph** (Ctrl/⌘+G), **⤢ Fit** to re-centre | — |
| Switch notebook (domain) | **📓 Name ▾** at the top left | `python3 wisewiki.py notebook use "ML Research"` or `-n "ML Research"` |
| Create a notebook | **📓 ▾ → New notebook…** | `python3 wisewiki.py notebook new "ML Research" --use` |
| Manage topics | **🏷** next to search | `python3 wisewiki.py topics`, `topic rename / untag / delete / move` |
| Undo a delete or move | **🏷 → Trash → Restore** | `python3 wisewiki.py trash` · `trash restore <id>` |
| Switch local ⇄ cloud | the **mode chip** in the top bar, e.g. `● Hybrid · llama3.1:8b + claude-…` | `python3 wisewiki.py use hybrid --cloud claude` |
| Models and API keys | **⚙ Models** | `python3 wisewiki.py providers`, `key claude`, `models claude`, `test claude` |
| Add, edit or remove providers | **⚙ Models → ＋ Add provider**, ✎, ✕ | `provider templates`, `provider add lmstudio --model …`, `provider set NAME …`, `provider remove NAME` |
| Switch the local server | **⚙ Models → Use as local** | `provider use-local lmstudio` |
| See tokens and cost | **📊 $x.xx** | `python3 wisewiki.py usage`, `budget --monthly 20` |
| Limit Brave or Tavily searches | **📊 $x.xx → Web search** | `python3 wisewiki.py budget --search brave --monthly-searches 2000` |
| Search the wiki | search box (top left) | `python3 wisewiki.py search transformers attention [--raw] [--topic ML]` |
| Rebuild indexes | — | `python3 wisewiki.py reindex` (catalog and search index) |
| See what each addition changed, and its checks | the result card in **💬 Chat** | `python3 wisewiki.py runs` |
| Undo an addition | **↩ Undo this** on the result card | `python3 wisewiki.py undo last` (or a run id) |
| Review proposed typed links | **🔗 N proposed links to review** (sidebar) or **Review** on the card | `python3 wisewiki.py links`, `links accept 1 3`, `links reject all` |

## How it works

![Architecture: interfaces, operations, engine core and notebook on disk, with local and opt-in cloud models](docs/images/architecture.png)

```mermaid
flowchart LR
  S["raw/ source<br/>file · URL · clip"] --> P["LLM: plan pages<br/>(JSON)"]
  P --> W["LLM: write or merge<br/>each page"]
  W --> X["LLM: source<br/>summary page"]
  X --> K["code: Sources links,<br/>index, log, topic hub"]
  K --> V["Viewer · Obsidian · agents"]
```

The LLM writes the prose, and plain Python does the bookkeeping that must always be correct. More diagrams (system, components, sequences, data model, security) are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

```
wisewiki/
├── wisewiki.py           # launcher: python wisewiki.py <command>
├── wisewiki/             # the package (Python stdlib only); see docs/ARCHITECTURE.md §2
│   ├── vault.py          # Vault (one notebook) and Library (all notebooks)
│   ├── ingestion.py      # Ingestor: sources → pages, checked and undoable
│   ├── answering.py      # Answerer: questions → answers
│   ├── linting.py        # Linter: health checks and fixes
│   ├── web_research.py   # Researcher, and deep.py: DeepResearcher
│   ├── …                 # topics, outputs, relations, timeline, search, routing, llm, metering…
│   ├── server.py · cli.py · mcp.py   # the web server, command line and MCP server
│   └── viewer/           # index.html (Obsidian-like viewer, no CDN) and clip.html (clipper)
├── pyproject.toml        # pip install . → a `wisewiki` command
├── vault/                # the "Main" notebook (also an Obsidian vault)
│   ├── AGENTS.md         # schema the LLM follows
│   ├── wisewiki.json      # this notebook's models, mode and routing
│   ├── raw/              # immutable sources (web snapshots in raw/web/)
│   ├── .trash/           # deleted topics, restorable
│   └── wiki/             # index.md, log.md, topics/, sources/, entities/, concepts/, analyses/
├── notebooks/<name>/     # other notebooks, same layout          (created when you add one)
├── notebooks.json        # notebook list, active notebook, budgets (created on first run)
├── .secrets.json         # API keys shared by all notebooks        (git-ignored)
├── .wisewiki/usage.jsonl  # one usage line per model call           (git-ignored)
├── tests/                # unittest suite with a fake LLM server
└── docs/                 # blog post, architecture, images
```

## Configuration

Each notebook has its own `wisewiki.json`. The ⚙ Models panel and the `use`, `set-model` and `price` commands edit it for you.

| key | default | meaning |
|---|---|---|
| `backend` | `ollama` | local model server: `ollama` or `openai` (LM Studio, llama.cpp, Jan, vLLM, LocalAI) |
| `base_url` | `http://localhost:11434` | e.g. `http://localhost:1234/v1` for LM Studio |
| `model` | `llama3.1:8b` | local model; bigger ones (e.g. `qwen2.5:14b`) write better pages |
| `num_ctx` | `16384` | Ollama context window |
| `max_source_chars` | `24000` | local window: longer sources are condensed first (or go to the cloud in Auto mode) |
| `max_pages_per_ingest` | `8` | max entity/concept pages touched per source |
| `max_query_pages` | `6` | pages read to answer a question |
| `profile` | `custom` | mode: `local`, `auto`, `hybrid`, `cloud`, `custom` or one of your `profiles` |
| `cloud_provider` | `claude` | cloud provider used by the auto/hybrid/cloud modes |
| `providers` | presets | per-provider overrides: `{"claude": {"model": "claude-opus-5-5"}}`, or new OpenAI-compatible providers |
| `routing` | all `local` | custom mode: step → provider, `auto:provider` or a fallback list |
| `profiles` | `{}` | your own named modes |
| `private_topics` | `[]` | topics that never go to a cloud model |
| `fallback_to_local` | `true` | retry failed cloud calls locally |
| `max_cloud_usd_per_run` | `0` | spending cap per ingest/query/lint (0 = none) |
| `prices` | `{}` | USD per 1M tokens for models not in the built-in table |
| `ocr` | `auto` | `auto` (Tesseract, else `ocr_provider`), `tesseract`, `llm` or `off` |
| `ocr_lang` | `eng` | Tesseract languages, e.g. `eng+deu` |
| `ocr_provider` | `""` | a vision-capable provider for OCR, e.g. a local `qwen2.5vl` or `llava` in Ollama |
| `ocr_max_pages` | `300` | OCR stops after this many pages per file |
| `search_index` | `true` | use the SQLite full-text index to pick pages (falls back to a plain keyword scan) |
| `embed_model` | `""` | optional embedding model for meaning-based search, e.g. `nomic-embed-text` |
| `embed_provider` | `local` | provider that serves `embed_model` (Ollama or OpenAI-compatible) |
| `ocr_min_confidence` | `60` | Tesseract pages below this average word confidence are re-read by `ocr_provider` |
| `vision_provider` | `""` | a vision model that describes images inside sources (off when empty); can differ from `ocr_provider` |
| `describe_images` | `auto` | `auto` (on when `vision_provider` is set) or `off` |
| `describe_max_images` / `describe_min_bytes` | `20` / `5000` | per-file cap, and the size below which images (icons, bullets) are skipped |
| `relations` | `auto` | typed links: `auto` (add high/medium confidence, queue low), `review` (queue all), `off` |
| `relation_types` | 9 types | the allowed link types and what each means (see below) |
| `research_provider` | `searxng` | where `/research` searches: `searxng` (self-hosted, free), `brave` or `tavily` |
| `searxng_url` | `http://127.0.0.1:8888` | your SearXNG instance (JSON output must be enabled) |
| `research_results` | `5` | new sources to save per research run |
| `research_min_chars` | `800` | pages with less readable text are skipped as too thin |
| `research_allow` / `research_block` | `[]` | only / never save these domains (subdomains count) |
| `search_prices` | Brave `0.005`, Tavily `0.008` | USD per search request, for metering and budgets |
| `budget.search` | `{}` | limits per search provider: `{"brave": {"monthly_searches": 2000, "daily_usd": 1}}` (keys `daily_searches`, `monthly_searches`, `daily_usd`, `monthly_usd`; shared by all notebooks) |
| `graph_expand` / `graph_weight` / `graph_weights` | on / `0.6` / per link type | follow links one hop from the best search hits; how much that counts; weight per relation type |
| `import_max_files` | `200` | files or pages one `import` may add |
| `wayback_url` | `https://web.archive.org` | Wayback Machine base (CDX API and snapshots) |
| `hook_timeout` | `60` | seconds a hook script may run |
| `output_max_pages` / `slide_max_bullets` | `25` / `6` | pages an output is built from; bullets per slide before code splits it |
| `stale_days` | `365` | entity and concept pages not updated for this long lose a confidence level and are listed by lint (0 = off) |

**Shared by all notebooks:**
- **Budgets:** daily and monthly, kept in `notebooks.json`.
- **API keys:** in `.secrets.json`, or environment variables.
- **The usage record:** `.wisewiki/usage.jsonl`.

**Overrides and locations:**
- **Environment variables:** any setting can be overridden this way, e.g. `WISEWIKI_MODEL=qwen2.5:14b`.
- **`WISEWIKI_HOME`:** moves the whole library, meaning the notebooks, keys and usage record.
- **`--vault path`:** works on a single folder outside the library.

## Notebooks and topics: keep each wiki clean

There are two levels of organisation:

| | **Notebook** | **Topic** |
|---|---|---|
| What it is | a separate wiki for one domain | a tag inside a notebook |
| Example | "ML Research", "Home & Health", "Work: Payments" | "Transformers", "RAG" inside ML Research |
| Has its own | sources, pages, index, log, graph, schema (`AGENTS.md`), model mode | hub page in `wiki/topics/` |
| Shares | API keys, the usage record and budgets (one spend total) | entity/concept pages with other topics |
| Use it when | the knowledge shouldn't mix, or needs different privacy (e.g. a Local-only Health notebook) | grouping and filtering within one domain |

**Notebooks.** Switch between them from **📓 Main ▾** at the top left, which also offers *New notebook…* and *Manage notebooks…*. Each new notebook starts empty, with its own `AGENTS.md`. The description you give is written into the schema to guide the LLM. On the command line:

```bash
python3 wisewiki.py notebooks                                   # list them (* = active)
python3 wisewiki.py notebook new "ML Research" --description "Deep-learning papers" --use
python3 wisewiki.py notebook use main
python3 wisewiki.py -n "ML Research" ingest paper.pdf           # work in a notebook without switching
python3 wisewiki.py notebook remove ml-research                 # unregisters it; the folder is kept
```

Your existing `vault/` becomes the **Main** notebook. New notebooks live in `notebooks/<name>/`, and the list is kept in `notebooks.json`. Each notebook is a normal folder of markdown, so you can open any of them in Obsidian as its own vault.

**Topics.** The **🏷** button next to the search box opens the topics manager:

- **Rename or merge:** renaming to an existing topic's name merges the two.
- **Remove tag:** the pages stay; only the tag and the hub page go.
- **Delete…:** first shows exactly what will happen. The topic's sources and the pages that exist only because of it go to the **trash**. Pages shared with other topics or sources are kept, minus the tag, and links to the deleted sources are removed.
- **Move to notebook…:** to an existing or new notebook, with two options:
  - *move pages as they are:* instant, and other pages' links that point outside the topic show as unresolved
  - *re-compile its sources there:* the cleanest result, and uses the LLM

  Tick *keep a copy here* to copy instead of move.
- **Trash:** every delete, untag and move-out can be restored, including edits to shared pages. *Delete forever* empties it.

```bash
python3 wisewiki.py topic rename "LLM KB" "Knowledge Bases"
python3 wisewiki.py topic untag Drafts
python3 wisewiki.py topic delete Transformers            # shows the plan
python3 wisewiki.py topic delete Transformers --yes      # does it (to trash)
python3 wisewiki.py topic move Transformers --to "ML Research" [--copy] [--reingest]
python3 wisewiki.py trash                                # list · trash restore <id> · trash empty [<id>]
```

**Splitting a mixed wiki:** tag sources by domain as you ingest. Then **Move** each topic into its own notebook with *re-compile*, which leaves every notebook with pages from its own domain only.

## Cloud models (optional): Claude, OpenAI, Grok

Local models handle most tasks well. Larger cloud models help with long sources (they can read about 150,000 characters before condensing, versus 24,000 locally), with merging new facts into existing pages, and with synthesis questions across many pages. Each task can be sent to a different provider:

| Task | What it does | Good candidate for cloud? |
|---|---|---|
| `condense` | turns long sources into notes, chunk by chunk | rarely (high volume, simple); local is fine |
| `plan` | decides which pages to create or update | sometimes |
| `write` | writes or merges each page (the most calls) | **yes**, the biggest quality gain |
| `source` | writes the source summary page | optional |
| `select` | picks pages to answer a question | rarely |
| `answer` | writes the answer with citations | **yes**, for synthesis |
| `lint` | contradiction and gap review | **yes**, it can read the whole wiki |

### Switching between local and cloud

The **mode chip** in the top bar shows what will run right now: the mode and the models it uses. A green dot means local only, pink means a cloud model is in use, red means the local server is down, and a spinner shows while a job runs. Click it to pick a mode (each option says which models it would use, and why), or to change the cloud model. Or use `wisewiki.py use <mode>`:

| Mode | What runs where | Use it when |
|---|---|---|
| **Local** | everything on your machine | offline, private, free |
| **Auto** | local, but a step moves to the cloud model when its content is too big for the local window, so it isn't condensed or cut off | you mostly want local, with long PDFs handled well |
| **Hybrid** | cloud for `plan`, `write`, `answer` and `lint`; local for `condense`, `source` and `select` | best quality per dollar |
| **Cloud** | every step on the cloud model | heavy research sessions |
| **Custom** | your own per-step routing | fine control |

Private topics stay local in every mode.

```bash
python3 wisewiki.py use hybrid --cloud claude --cap 0.50   # mode, which cloud model, max $ per run
python3 wisewiki.py key claude                             # paste an API key (hidden; saved to .secrets.json)
python3 wisewiki.py models claude                          # list the models the provider offers
python3 wisewiki.py set-model claude claude-opus-5-5        # pick one
python3 wisewiki.py test claude                            # tiny real call: checks key, model and network
python3 wisewiki.py providers                              # current mode, keys and per-step routing
python3 wisewiki.py ingest paper.pdf --llm cloud           # one-off: a mode or a provider for this run only
```

The **⚙ Models** panel in the viewer does the same with clicks:
- pick a mode
- choose which cloud model Auto, Hybrid and Cloud use
- set a spending cap per run and turn fallback on or off
- list private topics
- for each provider, pick a model from the fetched list, paste or remove an API key, and **Test** it
- edit the per-step routing table

The **Model** menu in Ask, Ingest, Lint and the clipper switches mode or provider for a single run.

**How a step chooses its model, in order:**
1. A private source or topic always runs locally.
2. A per-run choice (`--llm` or the Model menu) comes next.
3. Otherwise the mode's route for that step is used.

A route can be:
- **a provider name:** `"claude"`
- **"auto":** `"auto:claude"` uses Claude only when the content is larger than `max_source_chars`
- **a fallback chain:** `["claude", "openai", "local"]`

Providers without a key are skipped, and a failing provider passes the step to the next one in its chain. With `max_cloud_usd_per_run` set, the rest of a run moves to local once the estimated spend reaches the cap.

```json
"profile": "custom",
"cloud_provider": "claude",
"max_cloud_usd_per_run": 0.5,
"routing": { "plan": "auto:claude", "write": ["claude", "openai", "local"], "answer": "claude" },
"profiles": { "research": { "write": "claude", "answer": "openai", "lint": "claude" } },
"private_topics": ["Health", "Finances"]
```

Your own named profiles (like `research` above) appear in `use` and in the Model menus.

**API keys:** set environment variables, use `wisewiki.py key <provider>`, or paste them into ⚙ Models. They're stored in `.secrets.json` in the WiseWiki folder (or `$WISEWIKI_HOME`), shared by all notebooks. The file is git-ignored, never served and never shown again. Environment variables take precedence, and a notebook's own `.secrets.json` overrides the shared one.

### Usage metering, cost and budgets

Every model call, local or cloud, is metered from the token counts in the provider's own response:
- **Claude:** `input_tokens`, `output_tokens` and cache tokens. Thinking tokens are already inside `output_tokens`.
- **OpenAI:** `prompt_tokens`, `completion_tokens` (which include reasoning) and `cached_tokens`.
- **xAI:** prompt and completion tokens, plus reasoning tokens counted on top, plus the **exact cost** (`cost_in_usd_ticks`).

Each call is one line in `vault/.wisewiki/usage.jsonl`. That file stays on your machine: it's git-ignored and never served. A line records the time, run, operation, step, provider, model, tokens, cost, latency and any error.

```bash
python3 wisewiki.py usage                          # this month: cost, tokens, by model / step / operation, recent runs
python3 wisewiki.py usage --period day             # day | week | month | 30d | all
python3 wisewiki.py usage --csv usage.csv          # every call, for a spreadsheet
python3 wisewiki.py budget --daily 2 --monthly 20  # cloud stops at a limit; local keeps going
python3 wisewiki.py price my-new-model 1.5 6       # USD per 1M input / output tokens for a model not in the table
```

In the viewer, the **📊 $x.xx** badge shows this month's cloud cost. It turns amber at the warning threshold and red at the limit. Clicking it opens a dashboard with:
- totals and the share of tokens processed in the cloud
- daily and monthly budget bars (editable)
- a cost-per-day chart by provider
- breakdowns by model, step and operation
- recent runs, and a CSV export

Each ingest also writes its tokens and cost to `log.md`.

**How the cost is worked out:** tokens × list price per 1M tokens. The built-in table covers the current Claude, OpenAI and Grok models. Cache reads are charged at about 10% of the input price and cache writes at about 125%. When the API reports an exact cost (xAI), that figure is used instead. Calls to models with no known price are flagged *unpriced*, so add them with `price`. These are estimates, so compare with your provider console for invoicing.

**Budgets:** the router checks today's and this month's spend before every cloud call. You get a warning at 80% (adjustable). At the limit, the rest of the work runs locally instead of failing. `max_cloud_usd_per_run` adds a cap for each single run.

**Web search (Brave, Tavily):** each search request is a line in the same usage record, at `search_prices` (Brave $0.005, Tavily $0.008 by default; set your plan's real price). Paid searches are stopped by:
- **the daily and monthly budgets above**, shared with model calls;
- **limits per search provider**, because their plans count searches: per day and per month, in searches and/or dollars. Set them in 📊 Usage → **Web search**, or:
  ```bash
  python3 wisewiki.py budget --search brave --monthly-searches 2000
  python3 wisewiki.py budget --search tavily --monthly-usd 5 --daily-searches 50
  python3 wisewiki.py budget                      # shows spend, searches and limits
  ```
- The check runs **before** each request, so a limit is never overshot, even by deep research's parallel searches. At the limit that provider stops with a clear message, deep research stops after the current round and keeps what it found, and other providers (and free SearXNG) keep working.
- At 80% (the same warning share) the research card shows a ⚠ line and the 📊 badge turns amber; its tooltip lists searches per provider this month.

| Provider | API | Default model | Key variable |
|---|---|---|---|
| `local` | Ollama or any OpenAI-compatible server | `llama3.1:8b` | — |
| `claude` | Anthropic Messages API | `claude-sonnet-5-5` | `ANTHROPIC_API_KEY` |
| `openai` | OpenAI Chat Completions | `gpt-6.2-sol` | `OPENAI_API_KEY` |
| `grok` | xAI (OpenAI-compatible) | `grok-4.7` | `XAI_API_KEY` |

Model IDs change often, so check each provider's model list and override `model` as needed.

### Managing providers: add, edit, remove

Any number of local servers and cloud APIs can be configured, from **⚙ Models** or the command line. Ready-made templates fill in the address and API format:

| Kind | Templates |
|---|---|
| On this machine (no key) | `ollama`, `lmstudio` (port 1234), `llamacpp` (8080), `vllm` (8000), `jan` (1337), `localai` |
| Cloud (key needed) | `claude`, `openai`, `grok`, `gemini`, `mistral`, `groq`, `openrouter`, `deepseek` |
| Anything else | `custom`: any OpenAI-compatible URL. It counts as local if the URL is localhost or your LAN, otherwise as cloud |

```bash
python3 wisewiki.py provider templates                          # list them
python3 wisewiki.py provider add lmstudio                       # LM Studio on its default port
python3 wisewiki.py models lmstudio                             # what it has loaded
python3 wisewiki.py provider set lmstudio --model qwen2.5-14b-instruct
python3 wisewiki.py provider use-local lmstudio                 # every local step now uses LM Studio
python3 wisewiki.py provider add mistral --key                  # a cloud API; prompts for the key
python3 wisewiki.py provider add gpu-box -t custom --url http://192.168.1.20:8000/v1 --model llama-3.3-70b
python3 wisewiki.py provider remove grok --forget-key           # also deletes its stored key
```

- **The default local model.** `local` is the server every local step uses. **Use as local** (or `provider use-local NAME`) points it at another local provider, and the previous one stays in the list under its own name, so you can switch back.
- **Removing a provider** is safe. Any step routed to it goes back to local, and if it was the cloud model for Auto/Hybrid/Cloud, the next cloud provider takes over. With no cloud providers left, every mode runs locally. Built-in providers you remove can be added back with `provider add claude`.
- **Settings** live in the notebook's `wisewiki.json` under `providers` (plus `removed_providers` and `local_provider`). Keys never go there: they're kept in `.secrets.json` or environment variables.

**Privacy rules for cloud calls**
- **Private content stays local:** sources filed under a `private_topics` topic, or with `private: true` in their frontmatter, are always processed locally, and every page they produce is marked `private`.
- **Private pages are filtered out:** when a cloud model plans, answers or lints, private pages are removed from the index and from the page excerpts it receives. A private page that a public source touches is rewritten by the local model.
- **Fallback:** if a cloud call fails (no key, network down, rate limit), it is retried locally. Set `"fallback_to_local": false` to turn this off.
- **Logging:** each ingest logs the tokens used and an estimated cost per provider in `log.md`.

## Reading files and OCR

| Format | How it's read |
|---|---|
| `.md` `.txt` `.csv` `.tsv` `.json` `.yaml` `.xml` `.rst` `.org` `.tex`, code | as-is |
| `.html` | main content converted to text |
| `.docx` | paragraphs, with Word headings kept as markdown headings |
| `.pptx` | slides in presentation order: title, text, tables as markdown rows, then speaker notes |
| `.xlsx` | each sheet as a markdown table of cell values (formulas show their last saved value), first 2,000 rows per sheet |
| `.epub` | chapters in reading order, with title and author |
| `.pdf` | text layer via `pypdf`. Pages with no text layer (scans) are OCR'd |
| `.png` `.jpg` `.tif` `.webp` `.gif` `.bmp` | OCR |

**Handwriting and poor scans.** Tesseract reports how sure it is of every word. In `auto` mode, a page whose average confidence is below `ocr_min_confidence` (60%), or where it found almost no words, is re-read by the vision model in `ocr_provider` when one is set. The log says so, e.g. `p3: tesseract 41% sure → re-read with vision`. Without a vision model, Tesseract's text is kept and the page is flagged. For handwritten notebooks, `"ocr": "llm"` sends every page straight to the vision model.

OCR uses **Tesseract** when it's installed. Each scanned page is rendered at 200 dpi with `pdftoppm` (from Poppler) when available, otherwise the page's embedded image is used. Without Tesseract, set `ocr_provider` to a vision-capable provider and its model transcribes the page instead. For example:

```bash
ollama pull qwen2.5vl
python3 wisewiki.py provider add vision -t ollama --model qwen2.5vl
# then in wisewiki.json: "ocr_provider": "vision"
```

OCR calls to a vision model are metered like any other call. A cloud vision model is never used for a private source. With neither engine available, the PDF's text pages are still ingested and the log says how many scanned pages were skipped. In `ingest --all`, a file that can't be read is reported and the rest of the batch carries on.

### Image descriptions

Charts, diagrams and photos carry knowledge that text extraction misses. Set `vision_provider` (**⚙ Models → Describe images**) to a vision model, for example a local `qwen2.5vl` in Ollama. Each image inside a source is then described in a few sentences: chart type, axes and trend, diagram parts, people and objects, and short labels copied exactly. The description goes into the source text as a callout where the image sits:

```
> [!figure] Figure 2 (slide 7)
> A line chart titled Monthly active users: growth from 1.2M in January to 3.4M in June, flattening after April.
```

**Where:**
- images in Word files, at their position in the text;
- slides;
- the text pages of PDFs (scanned pages go to OCR instead);
- ebooks;
- image files (photos, whiteboards). A photo gets a description first, then any text OCR finds in it. With no OCR engine, the description alone is enough to ingest it.

**Kept cheap and clean:**
- Images under `describe_min_bytes` or smaller than 64 px are skipped: icons, bullets and spacers.
- The model answers `DECORATIVE` for logos and backgrounds, and those are dropped.
- The same image repeated in one file is described once.
- Descriptions are cached by image hash in `.wisewiki/vision-cache.json`, so re-ingesting costs nothing.
- At most `describe_max_images` images are described per file.
- Every call is metered (`op: describe`).
- A private source never goes to a cloud vision model.

`ocr_provider` and `vision_provider` are separate, so a strong OCR model and a general vision model can differ.

## Timeline

When sources give dates, pages get a `## Timeline` section:

```
## Timeline

- 2015-12-11: OpenAI is founded as a non-profit[^1]
- 2019-03: OpenAI LP is created[^2]
- 2023: the company launches ChatGPT Enterprise[^2]
```

**Code checks the section, not the model:**
- Dates are rewritten to ISO form: "April 4, 2023" becomes `2023-04-04`, and `2023` or `2023-04` are kept when that's all the source gives.
- Impossible dates, such as `2023-02-30` or month 13, are dropped and reported. The ingest check "timeline dates are valid" warns about them.
- Lines are sorted.
- An event without a footnote is credited to the source being ingested.

The section is the single source of truth, so a hand edit counts. Lint flags hand-written dates: a date that isn't in ISO form gets an AUTO fix, and an impossible one goes to REVIEW.

**Where events are gathered, rebuilt by code after every change:**
- **`wiki/timeline.md`:** every event in the notebook, grouped by year, with the page each came from. Duplicates across pages are merged.
- **Topic hubs:** each hub has a `## Timeline` section for its topic.
- **⏱ Timeline view** next to Graph: filter by topic or text, and click through to the page or source.
- **`index.jsonl`:** each page's `events` (date, what, sources).

## Search index

Each notebook keeps a full-text index in `.wisewiki/search.db`. It uses SQLite FTS5 with BM25 ranking and Porter stemming, and covers page titles, summaries, topics and bodies, plus raw text sources. It's updated incrementally before each search (only files whose size or time changed are re-read), it's git-ignored, and it can be deleted at any time: `reindex` rebuilds it.

It's used in three places:
- **Picking pages for a question.** Its best matches are passed to the selection step along with the catalog.
- **Big catalogs.** When `index.md` is too long for a prompt (hundreds of pages), the select and plan steps get the catalog lines for the most relevant pages, best first, instead of a catalog cut off alphabetically.
- **The viewer's search box.** Every word must match, the last word matches as a prefix, and results come with snippets.

**Meaning-based search (optional).** Keyword search misses a question worded differently from the page it needs, such as "taking care of my car" versus a page called "Automobile maintenance". To close that gap, set an embedding model:

```bash
ollama pull nomic-embed-text
# wisewiki.json: "embed_model": "nomic-embed-text"   (or ⚙ Models → Search and OCR)
python3 wisewiki.py reindex --embed     # optional: embed every page now instead of on the next question
```

How it works:
- **Vectors:** each page gets one vector (title, summary and the start of the body), stored in the same `search.db`. Pages are re-embedded only when they change.
- **Combining results:** for each question, the closest pages by meaning are merged with the keyword matches using Reciprocal Rank Fusion, and the closest few always make the cut.
- **Providers:** any Ollama or OpenAI-compatible embedding endpoint works.
- **Privacy and failures:** private pages are never sent to a cloud embedding model. If the embedding server is down, search falls back to keywords with one warning.

## Typed relationships between pages

A plain `[[link]]` says two pages are related, but not *how*. After each addition the model also proposes **typed links**, and code decides what happens to them. For example:
- [[Andrej Karpathy]] *defines* [[LLM Wiki]];
- [[LLM Wiki]] *contradicts* [[Retrieval-Augmented Generation]].

| Type | Meaning (FROM → TO) |
|---|---|
| `extends` | builds on, expands or refines the other page |
| `supports` | gives evidence or arguments for the other page |
| `contradicts` | conflicts with a claim on the other page |
| `uses` | uses the other as a method, tool, dependency or mechanism |
| `part_of` | is a component, section or sub-part of the other |
| `defines` | explicitly defines the other |
| `evaluates` | assesses, benchmarks, reviews or critiques the other |
| `supersedes` | replaces or makes the other (partly) obsolete |
| `mentions` | names the other without it being central |

Change the list per notebook in `wisewiki.json` → `relation_types`; the model is only ever offered the names you list.

**How it works:**
1. **Propose:** one extra model call (step `relate`, routed like any other step) sees the source, the pages it produced, and the nearest existing pages found by search. It returns proposals: from, type, to, a one-line reason and a confidence.
2. **Check:** code rejects a proposal, with a recorded reason, when:
   - a page doesn't exist;
   - it links a page to itself;
   - the type isn't on the list;
   - neither end belongs to this source;
   - or the link already exists.
3. **Apply or queue:** in `auto` mode, high and medium confidence links are written to the FROM page's frontmatter (`relations: [{"type", "to", "evidence", "confidence"}]`), with the source as evidence. Low confidence ones wait for you. In `review` mode, everything waits.
4. **Audit:** every proposal and decision is kept in `.wisewiki/proposals/<run>.json`. Links are part of the run, so **↩ Undo** removes them too.

**Where you see them:**
- **Result card:** "🔗 2 typed links added · 1 waiting for review · 3 rejected by the checks".
- **Sidebar:** shows **🔗 N proposed links to review**, which opens the review window (accept, reject, or all at once). Accepted links are checked again before they're written.
- **Relationships panel:** each page lists its links in both directions, with their evidence.
- **Graph:** typed links are coloured arrows, *contradicts* is dashed red, and there's a legend.
- **Other places:** `index.jsonl` includes each page's relations, the ingest checks include "relationships are valid", and lint lists links whose target or type no longer exists.

Markdown stays the source of truth: the links live in the pages, so Obsidian, git and any agent can read them.

## Checked, undoable additions

Every ingest (from the chat, the clipper, the command line or auto-ingest) is recorded as a **run**, and code, not the model, checks what it did. A model saying "done" is not enough.

**The checks**, shown on the result card as "✓ 6/7 checks passed":
- the raw source is saved;
- the source page was written and points back to the raw file;
- every page the plan named exists;
- every page has valid frontmatter;
- entity and concept pages link back to their source (provenance);
- every page is listed in `index.md` and `index.jsonl`;
- links resolve. A link to a page that doesn't exist yet is a warning, not a failure.

**The run record** is kept in `.wisewiki/runs/<run id>.json`, so you can see what each addition did. It holds:
- every page the run created or changed;
- each page's content before (as a snapshot) and its hash after;
- the result, the models used and the cost;
- the check results.

**Undo.** **↩ Undo this** on the card, or `wisewiki.py undo last`, puts the wiki back exactly as it was before that run:
- **Pages:** changed pages get their old content back, and pages the run created are removed. Topic hubs, `index.md` and `index.jsonl` are rebuilt.
- **Raw source:** it stays, and shows up as "not added yet".
- **Later edits are protected:** if a page was edited again after the run, by you or a later ingest, undo stops and lists those pages. `--force` (or confirming in the viewer) undoes anyway, and keeps the edited versions in `.wisewiki/runs/<id>/before-undo/`.

**`wiki/index.jsonl`** is the machine-readable catalogue, rebuilt by code next to `index.md`. It has one JSON record per page:
- **What the page is:** path, title, type and summary.
- **What it relates to:** topics, tags, sources, the raw file and URL.
- **When:** created and updated dates.
- **Flags and size:** whether it's private or a stub, and its word count.
- **A content hash:** a `sha256` of the file.

Tools and scripts can rely on it without parsing markdown, and later steps of the roadmap use it for lint drift checks and retrieval.

## Research: find sources, then decide

`/research <topic>` in the chat (or `wisewiki.py research "<topic>"`) **only finds and saves sources**. It never writes wiki pages. The card lists what it saved and offers **＋ Ingest these N**, so you decide what goes into the wiki.

**Search engines:**

| Engine | Cost | Setup |
|---|---|---|
| **SearXNG** (default) | free, and searches stay on your machine | `docker run -p 8888:8080 searxng/searxng`, then add `json` to `search: formats:` in its `settings.yml` |
| **Brave Search API** | about $5 per 1,000 searches (Brave includes monthly free credit) | `wisewiki.py key brave`, or paste the key in **⚙ Models → Research** |
| **Tavily** | $0.008 per basic search pay-as-you-go; 1,000 free a month | `wisewiki.py key tavily`, or **⚙ Models → Research** |

Keys go in `.secrets.json` with the model keys. Prices are in `search_prices`; check the providers' sites, since they change.

**What happens on a run:**
1. **Search:** one search request, metered in `usage.jsonl` like a model call. Paid searches count toward your budget and pause when the monthly budget is used up. A failed search costs nothing and says why (SearXNG not running, JSON output disabled, a bad key).
2. **Filter:** results on the block list, or off the allow list, are skipped.
3. **Save:** each result is fetched into `raw/web/` like a pasted link, with provenance in its frontmatter: `research_query`, `research_rank`, `research_provider`, `research_run` and the search snippet. Saving stops once enough new sources are saved.
4. **Skip:** URLs already saved in this notebook are listed as "already in this notebook", not saved twice. Pages with too little readable text (paywalls, JavaScript-only sites) are deleted again and listed as too thin. Fetch errors are listed with the reason.
5. **Check:** code compares `raw/` and the wiki before and after:
   - every reported source is on disk and not empty;
   - nothing unreported appeared;
   - no existing raw file changed;
   - **no wiki page changed**;
   - something new was saved. Finding only sources you already have is a warning.

A run that reports success but saved nothing fails its checks. The record is kept in `.wisewiki/research/<run>.json` and noted in `log.md`.

### Deep research: parallel angles, in rounds

Add `--deep`, `--rounds N` or `--min-time 30m` to `/research` and it runs as a deep research job:

```
/research gut microbiome --deep --min-time 1h --compile --new-notebook "Gut"
```

1. **Plan:** one model call (the `plan` step, routed like any other) splits the topic into angles and writes 2 web searches for each.
   - The 5 standard angles are academic, technical, applied, news and contrarian; `--deep` adds historical, adjacent fields and data.
   - A topic ending in `?` is split into sub-questions instead.
   - On the command line, `--plan` shows the searches and asks before running them.
2. **Search in parallel:** `deep_workers` threads (default 4) search and fetch at the same time. Each engine has its own cap (`search_concurrency`, e.g. 2 for SearXNG, so its upstream engines aren't hammered).
3. **Filter:** code
   - dedupes across angles and against the notebook;
   - applies the allow and block lists;
   - skips off-topic results (no topic words in the title or snippet) and thin pages;
   - alternates between angles, so each round covers every angle;
   - saves `deep_per_round` new sources (5, or 8 with `--deep`).

   Each saved file also records its angle and round.
4. **Chase gaps:** before every later round, a model call reads short summaries of what was saved and names what's missing: open questions, thin angles, one-sided claims. It writes new searches, never repeats an old one, and the card lists the gaps it found.
5. **Stop** when the first of these happens:
   - the time budget is used (`--min-time`);
   - the requested rounds are done;
   - `--max-sources` (default `deep_max_sources`, 40) is reached;
   - the run's search and model spend reaches `--max-usd` (default `deep_max_usd`, $1);
   - a round finds nothing new;
   - there are no new questions;
   - you press **⏹ Stop**, which finishes the round in progress first.
6. **Check:** the before/after checks of research mode run, and the card shows rounds, searches, new sources and gaps, sources by angle, and the reason it stopped.
7. **Compile (optional):** `--compile` ingests the saved sources one at a time. Each is its own checked, undoable run, so it shows up in `wisewiki.py runs`. Then a synthesis page answers "what do we now know about …?" and is filed as an analysis page. Without `--compile` nothing is written, and the card offers **＋ Ingest these N**.

**New notebook:** `--new-notebook ["Name"]` (or `--new-topic`) creates a notebook for the research, with your model settings, and runs it there. The card offers **📓 Open notebook**.

**Resume:** the run's state is saved every round in `.wisewiki/research/<run>.json`. If the server stops mid-run, the card offers **↻ Resume where it stopped**; on the command line, `wisewiki.py research --resume <run>`. A resumed run plans its next round from what was saved and never fetches a source twice.

**Locking:** a deep research job doesn't hold the notebook's write lock while it searches. You can keep reading, asking and editing; the lock is taken only while compiling.

### Thesis mode: test a claim

`/thesis <claim>` (or `/research --thesis <claim>`) runs deep research aimed at one claim and ends in a **verdict**: supported, partially supported, contradicted, mixed, or insufficient evidence. It isn't a summary.

1. **Make it testable:** the model lists the claim's variables, what we should find if it's true, and what would put it in trouble (falsification criteria).
2. **Search five angles in parallel:** supporting, opposing (null and negative results), mechanistic (does each causal step hold?), meta (reviews, meta-analyses, consensus) and adjacent (confounders, alternative explanations).
3. **Classify every source:** the model judges each saved source against the claim:
   - stance: supports, opposes, mixed or irrelevant;
   - strength: strong, moderate or weak;
   - kind: trial, meta-analysis, observational, animal…;
   - a one-line finding.

   Irrelevant sources are left out of the verdict.
4. **Fight confirmation bias:** code tallies the evidence (strong = 3, moderate = 2, weak = 1). Round 2 and later tell the model which side is weaker, and search mainly for that side. Thesis mode runs 2 rounds by default; `--rounds` and `--min-time` work as in deep research.
5. **Verdict, checked by code:** the model proposes a verdict from the evidence, and code holds it to its own tally:
   - fewer than 3 relevant sources means *insufficient evidence*;
   - *supported* needs more than twice as much weighted evidence for as against, otherwise it becomes *partially supported* or *mixed*;
   - *partially supported* needs more for than against;
   - *contradicted* needs more against than for.

   When code changes the verdict, the card and the page say why. For example: "the model said 'supported', but the weighted evidence is 4 for vs 9 against."
6. **Thesis page:** an analysis page `Thesis — <claim>` with:
   - the verdict callout and code's tally;
   - the testable form of the claim;
   - evidence for, against and mixed, each line footnoted to its saved source (URL and `raw/` file);
   - the strongest points on each side, open questions, and how it was researched.

   The page is one undoable run (**↩ Undo page**). The sources stay in `raw/web/` until you ingest them (**＋ Ingest the N sources**). Page confidence isn't shown on thesis pages, because the verdict is their trust signal.

## Outputs: reports, study guides, slides — from your own pages

Deep-research reports from AI providers draw on the open web. An **output** draws only on your wiki: the pages you have vetted, cited and linked. It's filed back into the wiki (`wiki/outputs/`), so the next output and the next answer can build on it.

| Command | You get | What code checks or does |
|---|---|---|
| `/report <subject>` | Summary, themed sections, where the pages disagree, gaps | links, citations |
| `/study-guide <subject>` | Key ideas, terms, how it fits together, 8–12 self-test questions with answers | at least 5 questions; questions don't count as claims |
| `/glossary <subject>` | One line per term | sorts A–Z, merges duplicates, **drops any term without a cited page** |
| `/compare A vs B` | A table with one column per item, then differences, similarities and when to choose which | every item must have a page; the table must have a column per item |
| `/slides <subject>` | A Marp deck: title, 6–12 slides, sources | **splits any slide with more than `slide_max_bullets` (6)**; adds the sources slide itself |
| `/timeline [subject] --topic T` | Dated events in order | **built entirely by code** from the pages' checked Timeline sections; no model, no cost |

Add `--topic Name` to build from a topic's pages. Otherwise the best pages for the subject are picked like an answer's: keyword and meaning search, then the `select` step, up to `output_max_pages` (25). Topic hubs and other outputs are never used as evidence.

**Checks on every output (except the timeline):**
- **Links:** every `[[link]]` must point to an existing page. Made-up links are turned into plain text and reported.
- **Scope:** citations to pages it wasn't given are flagged.
- **Grounding:** the share of claim lines (bullets, table rows and paragraphs of 6+ words, outside Gaps and Sources) that cite a page. Under 80% is a warning.

Grounding appears on the card, in the page's frontmatter and in the banner above the page. Each output is **one undoable run**, and the page ends with a **Built from** list.

**Slides:**
- **In the viewer:** a slide deck page shows as a grid of 16:9 slides. **▶ Present** goes full screen: arrows, space or click to move, Esc to leave.
- **Elsewhere:** the file is plain Marp markdown (`marp: true`), so it also opens in Marp, VS Code with the Marp extension, or `marp --pdf`.

**Keeping outputs current:** code records each source page's fingerprint when an output is built (`.wisewiki/outputs.json`). When one of those pages changes or is removed, the output's banner turns amber and lint lists it as "output out of date". **↻ Rebuild from current pages** (or `wisewiki.py output --rebuild "<title>"`) rewrites it in place as a new undoable run.

## Retrieval that follows links, usage, and a quality check

### Follow links
Search (keywords, plus meaning-based search when embeddings are on) finds the best pages. Then code adds the pages **they link to, one hop out**, weighted by link type:

| Link | Weight |
|---|---|
| `defines` | 1.0 |
| `supports`, `contradicts` | 0.9 (counter-evidence comes along too) |
| `part_of`, `extends` | 0.8 |
| `evaluates` | 0.7 |
| `uses`, `supersedes` | 0.6 |
| plain `[[link]]` | 0.4 |
| backlink | 0.3 |
| `mentions` | 0.3 |

- **Ranking:** the top search hits always keep their places. Neighbours of several hits, or ones linked by strong types, rise.
- **Excluded:** topic hubs and outputs are never used as bridges, since they link to everything.
- **Shown:** answers mark pages found this way with 🔗 and the reason ("supports ← [[Fermentation]]").
- **Where it applies:** answers, outputs and research.
- **Ingest planning:** the planner sees the closest existing pages and what they link to, so it reuses them instead of creating near-duplicates.
- **Settings:** `graph_expand` (on/off, also in ⚙ Models), `graph_weight` (how much the link list counts, default 0.6) and `graph_weights`.

### Usage
Every answer records the pages it read and the pages it cited (`.wisewiki/page-usage.jsonl`). Code also checks that **every cited page was actually given to the model**; if not, the answer card warns "cites N pages it was not given — check those claims."
- **Properties** show "read by N answers · cited M×".
- **Lint report:** lists the most-used pages and, after 10 or more answers, the pages no answer has ever read. Link those from related pages, or merge them.

### Quality check (eval)
A small test set of questions, each with the pages a good answer must find (`.wisewiki/eval.jsonl`).
- **Add one:** click **＋ Test question** under a good answer (its cited pages become the expected pages, and you can edit the list), or run `wisewiki.py eval add "…" --expect "A, B"`.
- **`/eval`** (free, no model) scores the search ranking:
  - **Found:** questions where an expected page made the top results;
  - **Recall:** the share of expected pages that made it;
  - **MRR:** how high the first one ranks.
- **`/eval --answer`** also runs every question and adds two scores:
  - **Read:** expected pages the answer actually read;
  - **Citations read:** cited pages the answer was actually given.
- **Comparison:** every run is saved (`.wisewiki/eval-runs/`) and compared with the previous one, showing which settings changed (graph on/off, embedding model, routing), ▲/▼ per score, and which questions are now found or missed.

Run it before and after changing a setting, and decide by the numbers.

## Inbox, hooks, notifications, archive and retract

### Clip into any notebook
The clipper has a **Notebook** picker next to **Topic**, so each clip can go to a different notebook and topic without switching what's open in the viewer.
- **Topic suggestions** come from the chosen notebook.
- **Per-site memory:** the clipper remembers the notebook and topic you last used **for each website**. Your next arXiv clip goes to ML › Papers, your next recipe site to Recipes › Baking, and the clipper says so ("Last clip from arxiv.org went to ML · Papers — change it if this one is different").
- **Where it lands:** the clip, its ingest and its chat entry all go to the chosen notebook. **Open in the wiki** switches to it.
- **Archived notebooks** aren't offered.

### Inbox
Every notebook can have an `inbox/` folder: drop files there (from a scanner, a phone sync folder, a download folder rule…).
1. **Waits** until a file has stopped changing for a few seconds.
2. **Cleans the name:** `Résumé (Final) v2!!.PDF` becomes `resume-final-v2.pdf`.
3. **Moves** it into `raw/inbox/<date>/`.
4. **Ingests** it as its own checked, undoable run.

Some files are set aside instead of ingested:
- **Duplicates** of a file already in `raw/` (same bytes) go to `inbox/_duplicates/`.
- **Unreadable file types** go to `inbox/_unsupported/`.
- **`.url` / `.webloc` shortcuts** are fetched as web pages.

Nothing is ever deleted. The chat shows **📥 N files in the inbox — Add them**. With `serve --auto`, every notebook's inbox (except archived ones) is processed automatically.

### Hooks
Scripts in `<notebook>/.wisewiki/hooks/`, named after an event, run on that event and receive the run record as JSON on stdin:

| Event | Gets | Can |
|---|---|---|
| `pre-ingest` | `{file, topic}` | refuse the file (exit non-zero; the stderr becomes the reason) or supply its text (print `{"text": "…"}`), e.g. a custom converter |
| `post-ingest` | the checked run: pages, checks, run id | notify, back up, sync |
| `post-query`, `post-lint`, `post-research`, `post-output` | the result | the same |

- **Naming:** `post-ingest.py`, `post-ingest-slack.sh` and `post-lint-backup.ps1` all match. `.py`, `.sh`, `.ps1`, `.bat`/`.cmd` and `.js` are run with the right interpreter, as is any executable file.
- **Environment:** hooks get `WISEWIKI_EVENT`, `WISEWIKI_VAULT` and `WISEWIKI_NOTEBOOK`.
- **Limits:** a hook times out after `hook_timeout` (60 s).
- **Errors:** a failing post-hook never breaks the work it reports on.
- **Log:** every run is recorded in `.wisewiki/hooks.log`.

**Safety:** a notebook folder can arrive by sync or download, so **no hook runs until you enable it in a terminal**: `python3 wisewiki.py hooks enable` shows each script and asks. Code records each script's fingerprint (outside the notebook, in the library folder), and a script that changes afterwards stops running until you enable it again. The viewer lists hooks under ⚙ Models but can't enable them.

### Notifications
The 🔕 / 🔔 bell in the chat header turns on browser notifications for jobs that take longer than 15 seconds and finish while you're in another tab. The tab title also shows ✓ or ✗.

### Archive a notebook
**Archive** (⚙ Manage notebooks, or `notebook archive`) hides a notebook from the switcher, the inbox watcher and cross-notebook reports, and deletes nothing. **Restore** brings it back. The active notebook can't be archived.

### Retract a source
**🗑 Retract this source…** on a source page (or `wisewiki.py retract "<source>"`) first shows the plan:
- the source page and its raw file are removed;
- entity and concept pages that rest **only** on this source are removed;
- every other page loses this source's citation, from its frontmatter, its Sources list and its footnotes (the rest are renumbered);
- answers and analyses that mention it are left alone and listed;
- outputs built from it are flagged out of date.

Applying it is **one undoable run**: `wisewiki.py undo <run>` puts every page and the raw file back exactly as they were.

### Reports across notebooks
`/report <subject> --from Health,ML --to Main` (and `/study-guide`, `/glossary`, `/slides` with `--from`) reads the listed notebooks without changing them and files the output in `--to` (default: the current notebook).
- **Links:** pages from other notebooks are linked as `[[nb:health/Vitamin D]]`. The viewer shows them with a 📓 notebook badge and switches notebook when you click one. Lint and the graph don't treat them as broken links.
- **Privacy:** routing follows **the strictest notebook involved**: if Health is on Local, the whole report is written locally, even if Main is on Hybrid. Private pages are left out of cloud calls in every notebook.
- **Checks:** code adds two to the usual output checks:
  - "paragraphs connect at least two pages";
  - "draws on every notebook".
- **Freshness:** fingerprints span notebooks, so editing a page in Health makes the Main report "out of date".

## Source revisions, bulk import, and connecting other AI tools

### Source revisions
Raw sources stay immutable, but the web changes. When you clip a page again, or press **↻ Check for a newer version** on a raw web page, the new text replaces the file and the previous one is moved to `raw/_revisions/<path>/<time>-<hash>.md`.
- **Nothing is lost:** each revision is a plain file, with a banner saying it's an earlier version; the current file gets `revision` and `supersedes` in its frontmatter.
- **Only real changes count:** the capture date and frontmatter are ignored when comparing, so an unchanged page makes no revision.
- **What changed:** the chat card shows lines added and removed and how similar the versions are. If the source was compiled, it re-compiles the pages built from it (undoable like any ingest).

### Bulk import
`/import` (or `wisewiki.py import`) brings in many sources at once, then adds them with the usual checks:
- **`git`:** a local folder or a repo URL (shallow clone). `--path`, `--glob` and `--rev` pick the files; each keeps `source_repo`, `source_path` and `source_commit`.
- **`sitemap`:** reads `sitemap.xml` (and sitemap indexes); `--match` filters URLs. Pages go through the same fetch and "too thin" check as research.
- **`wayback`:** saves distinct past versions of one page from the Wayback Machine (`--from`, `--to`, `--limit`), spread evenly over time.
- **Limits:** at most `import_max_files` per run (default 200). Each import writes a manifest to `.wisewiki/imports/`. Add `--ingest` to compile right away.

### Connect other AI tools (MCP)
`python3 wisewiki.py mcp` runs a read-only [Model Context Protocol](https://modelcontextprotocol.io) server over stdio, so Claude Desktop, Claude Code, Cursor and other MCP clients can use your wiki as a source.
- **Tools:** `search_wiki`, `read_page`, `list_pages`, `list_topics`, `get_timeline`. All are marked read-only; nothing can be written.
- **Opt-ins:** `--allow-ask` adds `ask_wiki` (answers with your configured model, and costs tokens); `--all-notebooks` adds `list_notebooks` and a `notebook` argument; `--include-private` includes private topics, which are hidden otherwise.

Claude Code:
```
claude mcp add wisewiki -- python3 /path/to/wisewiki.py --notebook main mcp
```
Claude Desktop or Cursor (MCP config file):
```json
{"mcpServers": {"wisewiki": {"command": "python3", "args": ["/path/to/wisewiki.py", "--notebook", "main", "mcp"]}}}
```
⚙ Models → **Connect other AI tools** shows both with the real paths filled in.

## Citations, confidence and lint

**Claim-level citations.** Pages cite *per paragraph*, not just in a list at the bottom. The writing prompt asks the model to end every factual paragraph or bullet with a footnote such as `[^1]`, defined at the end as `[^1]: [[Source Title]]`. Code then:
- renumbers footnotes 1, 2, 3… in order of first use, merges duplicates that cite the same source, and drops unused ones;
- measures **citation coverage**: the share of claim paragraphs (12+ words, outside Sources, quotes, tables and code) that carry a footnote;
- removes a footnote when the source it cites is deleted with its topic.

The viewer shows footnotes as superscripts with a "Sources for the claims above" list. They're plain markdown footnotes, so Obsidian renders them too.

**Page confidence** is computed by code, never by the model, for entity, concept and analysis pages:

| Level | When |
|---|---|
| **high** | 3 or more sources |
| **medium** | 2 sources |
| **low** | 1 source, or none |

A page drops one level if it's **contradicted** (a `contradicts` link points at it, or it carries a contradiction callout) or **stale** (not updated for `stale_days`). You see it:
- as a badge in the page's Properties, with the reason ("1 source, contradicted") and the citation coverage;
- next to each page an answer read, with a warning when an answer rests on low-confidence pages;
- in `index.jsonl` (`confidence`, `confidence_why`, `citation_coverage`);
- in the answer prompt, so the model can say when its answer rests on thin evidence.

**Lint** reports every finding with a **severity** (error, warning, note) and a **fix class**:

| Fix class | Meaning | Checks |
|---|---|---|
| **AUTO** | code can fix it safely | broken link → stub page · typed link to a missing page or removed type → remove it · `sources` entry with no source page → remove it · footnotes out of order or unused → renumber · `index.jsonl` out of date → rebuild |
| **SUGGEST** | a ready fix for you to accept | missing summary → the page's first sentence · raw files not added yet → add them |
| **REVIEW** | needs your judgement | orphan pages, thin pages, uncited claims, footnotes citing a non-source, low confidence, stale pages, possible duplicate titles, proposed links waiting, and the model's own review with `--llm` |

Lint itself never changes a page. It writes `wiki/lint report.md` (grouped by severity, each line tagged AUTO/SUGGEST/REVIEW) and `.wisewiki/lint.json` for tools. Fixes happen only when you ask:
- **Viewer:** the health-check card has **Apply N automatic fixes**, an **✓ Accept** button on each suggestion, and the review list. Applied fixes are struck through, and **↩ Undo these fixes** reverts them.
- **Command line:** `wisewiki.py lint --fix` applies the AUTO fixes.

Either way, fixes run as one recorded run, so `wisewiki.py undo last` reverts them.

## Chat and history

**💬 Chat** is where you work with a notebook. One box does everything:
- **Ask:** type a question and press Enter.
- **Add:** paste links, or attach or drop files, to add them to the current notebook.
- **Health check:** run one from **✓ Lint** or the start screen.

Each request becomes a message pair in the current chat:
- **While it runs:** the reply shows the steps as they happen (planning, each page written, OCR, reading pages…), with the full log under *Details*.
- **When it finishes:** the answer appears with its citations, or a card lists the new source page, the new pages (green) and the updated pages (blue), with the time, models, tokens and cost. If it fails, the error and a **↻ Try again** button appear.
- **Follow-up questions** in the same chat are sent with the earlier questions and answers, so "and how does that compare?" works.
- **Saving answers:** any answer can be filed into the wiki later with **📄 Save as page**, without asking again.

Chats are listed on the left by day and kept per notebook in `.wisewiki/threads/`. Web clips and files you add also start a chat, so everything that changed the wiki is there. Requests made from the command line or scripts don't create chats; they're recorded in `wiki/log.md` as before.

## Privacy and security

- **Local only by default:** the server listens on `127.0.0.1` and rejects other `Host` headers.
- **Writes are guarded:** every change must be JSON sent from the app itself, so other websites can't trigger ingests or change settings and keys.
- **Files are contained:** access is limited to the active notebook, and vault content is never served as HTML.
- **Clips need you:** the clip window saves nothing until you click Save.
- **Keys stay hidden:** API keys are kept in a git-ignored file and never shown again.
- **Other AI tools read only:** the MCP server has no write tools, hides private topics unless `--include-private`, and runs only when you start it.
- **What goes online:** with the default local routing, only fetching a URL you asked for. With a cloud mode, only the steps you routed are sent to that provider, and private topics never are.

> **Tip:** `notebooks/`, `notebooks.json`, keys, the usage record and the trash are already git-ignored. If you add your own notes to the bundled `vault/`, uncomment the `vault/raw/*` and `vault/wiki/*` lines in `.gitignore` so they stay out of the public repo.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The 39 tests run against a fake LLM server that speaks the Ollama, OpenAI-compatible and Anthropic formats, so no model or API key is needed. They cover:
- the full ingest, query, lint and clip cycle
- cloud routing and every mode, fallback chains and private-topic isolation
- usage metering (including xAI's exact cost and reasoning tokens) and budgets
- notebooks, topic rename, merge, untag, delete and move, with full restore
- the server's protection against cross-site requests CI runs it on Linux, macOS and Windows with Python 3.9 and 3.12.

## Roadmap

- [x] Web clipper, topics and topic hubs
- [x] Optional cloud models (Claude, OpenAI, Grok) with Local / Auto / Hybrid / Cloud modes
- [x] Usage metering, cost dashboard and budgets
- [x] Notebooks per domain; topic delete / move with a restorable trash
- [x] OCR for scanned PDFs and images, plus `.pptx`, `.xlsx` and `.epub` readers
- [x] Local full-text search index for large notebooks
- [x] Update in place when the same URL is clipped again (per notebook)
- [x] Add, edit and remove local and cloud providers; switch the default local server
- [x] Chat view with history, follow-ups and result cards
- [x] Checked run records for every ingest, exact undo, and `index.jsonl`
- [x] Typed relationships with proposals and a review queue (roadmap step 2)
- [x] Page confidence, claim-level citations, lint with fix classes (roadmap step 3)
- [x] Research mode with SearXNG, Brave or Tavily, checked before and after (roadmap step 4)
- [x] Deep research: parallel angles in rounds, gaps, budgets, stop, resume and compile (roadmap step 4b)
- [x] Thesis mode: evidence for and against, weaker side searched next, code-checked verdict (roadmap step 4c)
- [x] Outputs from your own pages: report, study guide, glossary, comparison, slides, timeline (roadmap step 5b)
- [x] Inbox, hooks, notifications, notebook archive, source retract, reports across notebooks (roadmap step 6)
- [x] Retrieval that follows typed links, page usage, citation check, eval with before/after scores (roadmap step 7)
- [x] Search limits per provider (searches or $, per day or month) on top of the shared budgets (v0.21)
- [x] Source revisions, bulk import (Git, sitemap, Wayback) and a read-only MCP server (roadmap step 8)
- [x] Image descriptions with a vision model, and a checked timeline (roadmap step 5)
- [x] Optional meaning-based search (embeddings, fused with BM25)
- [x] OCR fallback to a vision model for handwriting and poor scans
- [ ] Download images locally for clips
- [ ] Optional reconciliation with providers' billing APIs
- [ ] Optional git commit after each ingest
- [ ] Marp slide output from saved answers

## Credits

The pattern is [Andrej Karpathy's LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f). The viewer and clipper were inspired by Obsidian and Obsidian Web Clipper. This is an independent project with no affiliation to either.

## License

[MIT](LICENSE) © 2026 Nithin Devanand
