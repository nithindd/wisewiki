"""wisewiki.cli: Command-line interface."""

import argparse
import getpass
import json
import re
import threading
import time
from pathlib import Path

from .config import SEARCH_PROVIDERS, _env
from .llm import LLM, LLMError, PROVIDER_TEMPLATES, providers
from .metering import _limit_text, budget_status, search_usage, usage_csv, usage_summary
from .readers import ocr_engine
from .vault import Library, Vault
from .routing import PROFILES, describe_route, list_models, profile_routing, test_provider
from .settings import (
    add_provider, provider_listing, remove_provider, save_config, save_secret, update_provider,
    use_local_provider
)
from .jobs import parse_duration
from .relations import decide_proposal, list_proposals
from .search import SearchIndex
from .hooks import HOOK_EVENTS, hooks_set, hooks_status
from .web import refresh_source
from .topic_ops import (
    delete_topic, empty_trash, list_trash, move_topic, plan_topic_delete, rename_topic, restore_trash,
    topic_members, topics, untag_topic
)
from .answering import query
from .ingestion import ingest, list_runs, undo_run
from .importer import import_sources
from .evaluation import eval_add, eval_remove, eval_set, run_eval
from .inbox import inbox_and_ingest, process_inbox
from .outputs import make_output
from .retraction import retract
from .web_research import research
from .deep import deep_research
from .linting import lint
from .mcp import mcp_serve
from .scaffold import init_vault
from .server import serve


# ───────────────────────────── CLI ─────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(prog="wisewiki", description="WiseWiki: a local, Karpathy-style LLM wiki")
    ap.add_argument("-n", "--notebook", metavar="NAME", help="notebook to work in (default: the active one)")
    ap.add_argument("--vault", default=_env("VAULT"), help="use a vault folder directly, outside the notebook library")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init", help="create a vault")
    s.add_argument("--force", action="store_true")
    s = sub.add_parser("ingest", help="compile source files into the wiki")
    s.add_argument("files", nargs="*", help="files or http(s) URLs")
    s.add_argument("--topic", help="file the source(s) under this topic (creates/updates a topic hub page)")
    s.add_argument("--all", action="store_true", help="ingest every raw/ file not yet ingested")
    s.add_argument("--llm", metavar="NAME", help="provider (local, claude, openai, grok…) or profile (local, auto, hybrid, cloud) for this run")
    s = sub.add_parser("query", help="ask the wiki a question")
    s.add_argument("question", nargs="+")
    s.add_argument("--save", action="store_true", help="file the answer back into the wiki")
    s.add_argument("--topic", help="only use pages filed under this topic")
    s.add_argument("--llm", metavar="NAME", help="provider (local, claude, openai, grok…) or profile (auto, hybrid, cloud) for this run")
    s = sub.add_parser("research", help="search the web and save sources into raw/web (never writes wiki pages)")
    s.add_argument("query", nargs="*")
    s.add_argument("-n", type=int, help="how many sources to save (default: research_results)")
    s.add_argument("--topic", help="file the saved sources under this topic")
    s.add_argument("--provider", choices=list(SEARCH_PROVIDERS), help="searxng, brave or tavily for this run")
    s.add_argument("--ingest", action="store_true", help="ingest the saved sources right after (you are asked first)")
    s.add_argument("--deep", action="store_true", help="deep research: 8 angles searched in parallel (default 5 with --rounds/--min-time)")
    s.add_argument("--rounds", type=int, help="research in rounds; each round searches the gaps the last one found")
    s.add_argument("--min-time", help="keep researching in rounds for this long, e.g. 30m, 1h")
    s.add_argument("--max-sources", type=int, help="stop after this many new sources (default deep_max_sources)")
    s.add_argument("--max-usd", type=float, help="stop when search + model spend for this run reaches this")
    s.add_argument("--compile", action="store_true", help="ingest the sources and write a synthesis page at the end")
    s.add_argument("--new-notebook", nargs="?", const="", metavar="NAME", help="create a notebook for this research (default name: the topic)")
    s.add_argument("--plan", action="store_true", help="show the planned searches and ask before running")
    s.add_argument("--resume", metavar="RUN", help="continue an interrupted deep research run")
    s.add_argument("--thesis", action="store_true", help="test a claim: evidence for and against in rounds, then a code-checked verdict page")
    s = sub.add_parser("output", help="build a report, study guide, glossary, comparison, slides or timeline from the wiki's pages")
    s.add_argument("kind", nargs="?", help="report | study-guide | glossary | comparison | slides | timeline")
    s.add_argument("subject", nargs="*", help="what it is about (for a comparison: A vs B)")
    s.add_argument("--topic", help="build from the pages of this topic")
    s.add_argument("--rebuild", metavar="TITLE", help="rebuild an existing output from the current pages")
    s.add_argument("--from", dest="from_nb", metavar="NB1,NB2", help="build from these notebooks' pages (a cross-notebook report)")
    s.add_argument("--to", dest="to_nb", metavar="NB", help="file the output in this notebook (default: the current one)")
    s = sub.add_parser("mcp", help="serve this wiki read-only to other AI tools over MCP (stdin/stdout)")
    s.add_argument("--allow-ask", action="store_true", help="also offer ask_wiki, which answers with this wiki's own model")
    s.add_argument("--include-private", action="store_true", help="include private pages (left out by default)")
    s.add_argument("--all-notebooks", action="store_true", help="let tools pick any notebook (default: only --notebook / the active one)")
    s = sub.add_parser("refresh", help="check a web source for a newer version (the old one is kept in raw/_revisions/)")
    s.add_argument("source", help="raw file path or source page title")
    s.add_argument("--ingest", action="store_true", help="re-ingest it when it changed")
    s = sub.add_parser("import", help="bulk import into raw/: git repo or folder, sitemap, or Wayback Machine history")
    s.add_argument("kind", choices=["git", "sitemap", "wayback"])
    s.add_argument("target", help="git URL or folder · site or sitemap URL · page URL")
    s.add_argument("--path", help="git: only this sub-folder")
    s.add_argument("--glob", help="git: only files matching these patterns, e.g. '*.md,*.pdf'")
    s.add_argument("--rev", help="git: branch or tag")
    s.add_argument("--match", help="sitemap: only URLs matching this regex, e.g. /blog/")
    s.add_argument("--limit", type=int, help="most files / pages / versions to take")
    s.add_argument("--from", dest="frm", help="wayback: from year (or YYYYMMDD)")
    s.add_argument("--to", help="wayback: to year (or YYYYMMDD)")
    s.add_argument("--topic")
    s.add_argument("--ingest", action="store_true", help="ingest everything imported right after")
    s = sub.add_parser("eval", help="score retrieval on a test set of questions (add | list | remove | run)")
    s.add_argument("action", nargs="?", choices=["run", "add", "list", "remove"], default="run")
    s.add_argument("question", nargs="*")
    s.add_argument("--expect", help="for add: the pages a good answer must find, comma-separated")
    s.add_argument("--answer", action="store_true", help="also run each question through the model (costs model calls)")
    s.add_argument("--k", type=int, help="how many top results count (default: max_query_pages)")
    s = sub.add_parser("inbox", help="move files from inbox/ into raw/ and add them")
    s.add_argument("--no-ingest", action="store_true", help="only move them into raw/")
    s.add_argument("--topic")
    s = sub.add_parser("retract", help="remove a source and what rests only on it (dry run unless --apply)")
    s.add_argument("source", help="source page title or raw file path")
    s.add_argument("--apply", action="store_true")
    s = sub.add_parser("hooks", help="list, enable or disable hook scripts in .wisewiki/hooks/")
    s.add_argument("action", nargs="?", choices=["list", "enable", "disable"], default="list")
    s.add_argument("scripts", nargs="*", help="script names (default: all)")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask")
    s = sub.add_parser("lint", help="health-check the wiki")
    s.add_argument("--fix", action="store_true", help="apply the automatic (AUTO) fixes as one undoable run")
    s.add_argument("--llm", nargs="?", const="", metavar="PROVIDER",
                   help="also ask an LLM for contradictions and gaps (optionally name the provider)")
    s = sub.add_parser("serve", help="run the Obsidian-like viewer")
    s.add_argument("--port", type=int, default=8787)
    s.add_argument("--no-browser", action="store_true")
    s.add_argument("--auto", action="store_true", help="auto-ingest new files dropped into raw/")
    sub.add_parser("status", help="show config, LLM connection and pending sources")
    s = sub.add_parser("reindex", help="rebuild wiki/index.md and the search index")
    s.add_argument("--embed", action="store_true", help="also (re)build the embedding vectors for meaning-based search now")
    sub.add_parser("runs", help="recent ingest runs: what each changed and whether its checks passed")
    s = sub.add_parser("links", help="typed links waiting for review: list, accept or reject")
    s.add_argument("action", nargs="?", choices=["list", "accept", "reject"], default="list")
    s.add_argument("which", nargs="*", help="numbers from `links list`, or 'all'")
    s = sub.add_parser("undo", help="undo an ingest run: restore the pages it changed, remove the pages it created")
    s.add_argument("run", help="run id (see `runs`), or 'last'")
    s.add_argument("--force", action="store_true", help="undo even if pages were changed again after the run")
    s = sub.add_parser("search", help="full-text search of the wiki (and raw text files with --raw)")
    s.add_argument("terms", nargs="+")
    s.add_argument("--raw", action="store_true", help="include raw/ source files")
    s.add_argument("--topic")
    s.add_argument("-n", type=int, default=15)
    sub.add_parser("topics", help="list topics")
    s = sub.add_parser("topic", help="manage a topic: rename | untag | delete | move")
    tsub = s.add_subparsers(dest="tcmd", required=True)
    t = tsub.add_parser("rename", help="rename a topic (merges if the new name exists)")
    t.add_argument("topic"); t.add_argument("new_name")
    t = tsub.add_parser("untag", help="remove the topic tag from its pages; pages stay")
    t.add_argument("topic")
    t = tsub.add_parser("delete", help="delete the topic and pages/sources that exist only because of it (to trash)")
    t.add_argument("topic"); t.add_argument("--yes", action="store_true", help="do it (without this, only show the plan)")
    t = tsub.add_parser("move", help="move a topic into another notebook (creates it if needed)")
    t.add_argument("topic"); t.add_argument("--to", required=True, metavar="NOTEBOOK")
    t.add_argument("--copy", action="store_true", help="copy instead of move")
    t.add_argument("--reingest", action="store_true", help="re-compile the sources in the new notebook instead of copying pages")
    t.add_argument("--llm", metavar="NAME")
    s = sub.add_parser("notebooks", help="list notebooks")
    s = sub.add_parser("notebook", help="manage notebooks: new | use | rename | remove")
    nsub = s.add_subparsers(dest="ncmd", required=True)
    t = nsub.add_parser("new", help="create a notebook (a separate wiki for one domain)")
    t.add_argument("name"); t.add_argument("--description", default="")
    t.add_argument("--use", action="store_true", help="switch to it")
    t = nsub.add_parser("use", help="switch the active notebook"); t.add_argument("name")
    t = nsub.add_parser("rename", help="rename a notebook"); t.add_argument("name"); t.add_argument("new_name")
    t.add_argument("--description")
    t = nsub.add_parser("remove", help="unregister a notebook (its folder is kept)"); t.add_argument("name")
    t = nsub.add_parser("archive", help="archive a notebook: hidden from the switcher, inbox and cross-notebook reports"); t.add_argument("name")
    t = nsub.add_parser("restore", help="restore an archived notebook"); t.add_argument("name")
    s = sub.add_parser("trash", help="list, restore or empty the trash")
    s.add_argument("action", nargs="?", default="list", choices=["list", "restore", "empty"])
    s.add_argument("id", nargs="?")
    sub.add_parser("providers", help="list LLM providers, API-key status, the active profile and task routing")
    s = sub.add_parser("provider", help="manage providers: list | templates | add | set | remove | use-local")
    psub = s.add_subparsers(dest="pcmd", required=True)
    psub.add_parser("list", help="same as `providers`")
    psub.add_parser("templates", help="ready-made settings for Ollama, LM Studio, llama.cpp, vLLM, Jan, Claude, OpenAI, Grok…")
    for verb in ("add", "set"):
        x = psub.add_parser(verb, help="add a provider" if verb == "add" else "change a provider ('local' = the default local server)")
        x.add_argument("name")
        if verb == "add":
            x.add_argument("--template", "-t", help="a template id (default: the name if it is one, else custom)")
            x.add_argument("--key", action="store_true", help="prompt for the API key and store it (hidden)")
        x.add_argument("--url", dest="base_url", help="base URL, e.g. http://127.0.0.1:1234/v1")
        x.add_argument("--model")
        x.add_argument("--backend", choices=["ollama", "openai", "anthropic"])
        x.add_argument("--key-env", dest="api_key_env", help="environment variable holding the key, e.g. MY_API_KEY")
        x.add_argument("--label")
        x.add_argument("--window", dest="max_source_chars", type=int, help="characters of source it reads before condensing")
        g = x.add_mutually_exclusive_group()
        g.add_argument("--cloud", dest="cloud", action="store_const", const=True, help="treat as cloud (needs a key, budgets apply)")
        g.add_argument("--local", dest="cloud", action="store_const", const=False, help="treat as running on this machine or LAN")
    x = psub.add_parser("remove", help="remove a provider; routes that named it fall back to local")
    x.add_argument("name")
    x.add_argument("--forget-key", action="store_true", help="also delete its stored API key")
    x = psub.add_parser("use-local", help="make a local provider (e.g. lmstudio) the default local model")
    x.add_argument("name")
    s = sub.add_parser("use", help="switch profile: local | auto | hybrid | cloud | custom (or one of yours)")
    s.add_argument("profile")
    s.add_argument("--cloud", metavar="PROVIDER", help="cloud provider the profile should use (claude, openai, grok…)")
    s.add_argument("--cap", type=float, metavar="USD", help="max cloud spend per run (0 = no cap)")
    s = sub.add_parser("models", help="list the models a provider offers")
    s.add_argument("provider", nargs="?", default="local")
    s = sub.add_parser("set-model", help="choose the model for a provider, e.g. set-model claude claude-opus-5-5")
    s.add_argument("provider")
    s.add_argument("model")
    s = sub.add_parser("key", help="store an API key for a provider in .secrets.json (prompted, not echoed)")
    s.add_argument("provider")
    s.add_argument("--remove", action="store_true")
    s = sub.add_parser("usage", help="token use and cost by provider, model, step and day")
    s.add_argument("--period", default="month", choices=["day", "week", "month", "30d", "all"])
    s.add_argument("--runs", type=int, default=10, help="how many recent runs to list")
    s.add_argument("--csv", metavar="FILE", help="export every call in the period to CSV")
    s = sub.add_parser("budget", help="set daily/monthly cloud budgets (cloud stops at the limit, local continues)")
    s.add_argument("--daily", type=float, metavar="USD")
    s.add_argument("--monthly", type=float, metavar="USD")
    s.add_argument("--warn", type=float, metavar="FRACTION", help="warn at this share of a budget (default 0.8)")
    s.add_argument("--clear", action="store_true")
    s.add_argument("--search", choices=["brave", "tavily", "searxng"], help="set limits for this search provider instead")
    s.add_argument("--daily-searches", type=int, metavar="N")
    s.add_argument("--monthly-searches", type=int, metavar="N")
    s.add_argument("--daily-usd", type=float, metavar="USD", help="with --search: daily $ limit for that provider")
    s.add_argument("--monthly-usd", type=float, metavar="USD", help="with --search: monthly $ limit for that provider")
    s = sub.add_parser("price", help="set the price of a model in USD per 1M tokens, e.g. price my-model 1.5 6")
    s.add_argument("model")
    s.add_argument("input", type=float)
    s.add_argument("output", type=float)
    s = sub.add_parser("test", help="send a tiny request to a provider to check key, model and network")
    s.add_argument("provider", nargs="?", default="local")
    a = ap.parse_args(argv)

    lib = None if a.vault else Library()
    if a.cmd == "init":
        v = init_vault(a.vault or (lib.path(lib.active())), a.force)
        print(f"vault ready at {v.root}\nnext: python wisewiki.py ingest --all   then   python wisewiki.py serve")
        return
    if a.cmd in ("notebooks", "notebook"):
        if not lib:
            raise SystemExit("notebooks are not available with --vault")
        try:
            if a.cmd == "notebook" and a.ncmd == "new":
                slug = lib.create(a.name, a.description, template=lib.vault())
                if a.use:
                    lib.use(slug)
                print(f"created notebook '{a.name}' at {lib.path(slug)}" + ("  (now active)" if a.use else f"  — switch with: notebook use {slug}"))
            elif a.cmd == "notebook" and a.ncmd == "use":
                slug = lib.use(a.name)
                if not (lib.path(slug) / "wiki").is_dir():
                    init_vault(lib.path(slug), sample=False)
                print(f"active notebook → {lib.data()['notebooks'][slug]['name']}")
            elif a.cmd == "notebook" and a.ncmd == "rename":
                lib.rename(a.name, a.new_name, a.description)
                print("renamed")
            elif a.cmd == "notebook" and a.ncmd in ("archive", "restore"):
                lib.archive(a.name, a.ncmd == "archive")
                print(f"{a.ncmd}d")
            elif a.cmd == "notebook" and a.ncmd == "remove":
                folder = lib.remove(a.name)
                print(f"unregistered. The folder is kept: {folder}")
            else:
                for nb in lib.listing():
                    print(f"{'*' if nb['active'] else ' '} {nb['name']:24s} {nb['pages']:5d} pages {nb['sources']:4d} sources  "
                          f"[{nb['slug']}]  {nb['path']}" + ("" if nb["exists"] else "  (missing)") +
                          (f"  (archived {nb['archived']})" if nb["archived"] else "") + (f"  📥 {nb['inbox']} in inbox" if nb["inbox"] else ""))
                    if nb["description"]:
                        print(f"    {nb['description']}")
        except ValueError as e:
            raise SystemExit(str(e))
        return
    if lib:
        try:
            vault = lib.vault(a.notebook)
        except ValueError as e:
            raise SystemExit(str(e))
        if not lib.file.exists():
            lib.save(lib.data())            # remember the default "Main" notebook
    else:
        vault = Vault(a.vault)
    if not vault.exists():
        init_vault(vault.root, sample=not vault.library or vault.notebook == "main")
        print(f"(created a new vault at {vault.root})")
    try:
        if a.cmd == "ingest":
            files = vault.pending_raws() if a.all else a.files
            if not files:
                print("nothing to ingest — add files to raw/ or pass file paths")
            failed = []
            for f in files:
                try:
                    ingest(vault, f, topic=a.topic, llm=a.llm)
                except SystemExit as e:          # one unreadable file must not stop the batch
                    if len(files) == 1:
                        raise
                    print(f"✗ {f}: {e}")
                    failed.append(str(f))
            if failed:
                raise SystemExit(f"{len(failed)} of {len(files)} files could not be ingested")
        elif a.cmd == "query":
            r = query(vault, " ".join(a.question), a.save, topic=a.topic, llm=a.llm)
            print("\n" + r["answer"])
        elif a.cmd == "research" and (a.deep or a.rounds or a.min_time or a.compile or a.resume or a.new_notebook is not None or a.thesis):
            q = " ".join(a.query)
            target = vault
            if a.new_notebook is not None and not a.resume:
                lib = Library()
                slug = lib.create(a.new_notebook or q[:60], description=f"Research notebook: {q}", template=vault)
                target = lib.vault(slug)
                print(f"created notebook '{a.new_notebook or q[:60]}' ({slug})")

            def approve(tasks):
                print("\nPlanned searches:")
                for x in tasks:
                    print(f"  [{x['angle']}] {x['query']}")
                return input("Run these? [Y/n] ").strip().lower() in ("", "y", "yes")
            stop = threading.Event()
            try:
                r = deep_research(target, q, deep=a.deep, rounds=a.rounds, min_time=parse_duration(a.min_time), max_sources=a.max_sources,
                                  max_usd=a.max_usd, per_round=a.n, provider=a.provider, file_topic=a.topic, compile=a.compile,
                                  stop=stop, resume=a.resume, approve=approve if a.plan else None, thesis=a.thesis)
            except KeyboardInterrupt:
                raise SystemExit("\nstopped — continue later with: wisewiki.py research --resume <run id shown above>")
            except ValueError as e:
                raise SystemExit(f"✗ {e}")
            if r.get("cancelled"):
                raise SystemExit("cancelled")
            for c in r["checks"]:
                print(f"  {'✓' if c['ok'] else '⚠' if c['level'] == 'warn' else '✗'} {c['check']}" + (f" — {c['detail']}" if c["detail"] else ""))
            print(f"\n{len(r['saved'])} new source(s) by angle: " + ", ".join(f"{k} {v}" for k, v in r["angles"].items()) + f"  ·  {r['usage']}")
            if r.get("thesis"):
                b = r["balance"]
                print(f"\nVERDICT: {r['verdict'].upper()}" + (f"  (code: {r['verdict_note']})" if r["verdict_note"] else ""))
                print(f"evidence: {b['count']['supports']} for · {b['count']['opposes']} against · {b['count']['mixed']} mixed  "
                      f"(weighted {b['score']['supports']} vs {b['score']['opposes']})")
                print(f"thesis page: [[{r['page']}]]  — undo with: wisewiki.py undo {r['page_run']}")
            if r.get("synthesis"):
                print(f"synthesis page: [[{r['synthesis']}]]")
            elif r["saved"] and not a.compile:
                print("Nothing was added to the wiki. To add them: python3 wisewiki.py ingest " + " ".join(f'"{s["path"]}"' for s in r["saved"]))
        elif a.cmd == "research":
            if not a.query:
                raise SystemExit("what should I research? e.g. wisewiki.py research \"graph-aware RAG\"")
            try:
                r = research(vault, " ".join(a.query), a.n, a.topic, a.provider)
            except ValueError as e:
                raise SystemExit(f"✗ {e}")
            for c in r["checks"]:
                print(f"  {'✓' if c['ok'] else '⚠' if c['level'] == 'warn' else '✗'} {c['check']}" + (f" — {c['detail']}" if c["detail"] else ""))
            for s_ in r["skipped"] + r["failed"]:
                print(f"  – {s_['title']}: {s_['why']}")
            if r["saved"]:
                files = [s_["path"] for s_ in r["saved"]]
                if a.ingest and input(f"Ingest these {len(files)} source(s) now? [y/N] ").strip().lower() in ("y", "yes"):
                    for f in files:
                        ingest(vault, vault.root / f, topic=a.topic)
                else:
                    print(f"\nSaved {len(files)} source(s); none were added to the wiki. To add them:\n  python3 wisewiki.py ingest " +
                          " ".join(f'"{f}"' for f in files))
        elif a.cmd == "mcp":
            mcp_serve(vault, a.allow_ask, a.include_private, a.all_notebooks)
        elif a.cmd == "refresh":
            raw = a.source
            if not (vault.root / raw).is_file():
                p_ = vault.find(a.source)
                raw = (vault.read_page(p_)[0].get("raw") if p_ else None) or ""
            try:
                r = refresh_source(vault, raw)
            except ValueError as e:
                raise SystemExit(f"✗ {e}")
            print(f"{r['path']}: {r['status']}" + (f" (+{r['added']} / −{r['removed']} lines; previous version: {r['revision']})" if r["status"] == "changed" else ""))
            if r["status"] == "changed" and a.ingest:
                ingest(vault, vault.root / r["path"])
        elif a.cmd == "import":
            try:
                r = import_sources(vault, a.kind, a.target, a.path, a.glob, a.rev, a.match, a.limit, a.frm, a.to, a.topic)
            except ValueError as e:
                raise SystemExit(f"✗ {e}")
            for c in r["checks"]:
                print(f"  {'✓' if c['ok'] else '✗'} {c['check']}" + (f" — {c['detail']}" if c["detail"] else ""))
            if a.ingest:
                for s_ in r["saved"]:
                    try:
                        ingest(vault, vault.root / s_["path"], topic=a.topic)
                    except (SystemExit, LLMError) as e:
                        print(f"✗ {s_['path']}: {e}")
            elif r["saved"]:
                print(f"Nothing was added to the wiki yet. Add them with: wisewiki.py ingest --all")
        elif a.cmd == "eval":
            try:
                if a.action == "add":
                    r = eval_add(vault, " ".join(a.question), a.expect or "")
                    print(f"added — {r['total']} test question(s); expects: " + ", ".join(r["expect"]))
                elif a.action == "remove":
                    print(f"{eval_remove(vault, ' '.join(a.question))} test question(s) left")
                elif a.action == "list":
                    for r in eval_set(vault):
                        print(f"- {r['q']}\n    expects: " + ", ".join(r["expect"]))
                else:
                    r = run_eval(vault, a.k, a.answer)
                    for c in r["changed"]:
                        print(f"  {'↑ now found' if c['now'] == 'found' else '↓ now missed'}: {c['q']}")
                    if r["previous"]:
                        diff = {k_: (r["previous"]["settings"].get(k_), v) for k_, v in r["settings"].items() if r["previous"]["settings"].get(k_) != v}
                        if diff:
                            print("  settings changed since the last run: " + ", ".join(f"{k_}: {o} → {n_}" for k_, (o, n_) in diff.items()))
            except ValueError as e:
                raise SystemExit(f"✗ {e}")
        elif a.cmd == "inbox":
            if a.no_ingest:
                r = process_inbox(vault, settle=0)
                print(f"moved {len(r['moved'])} file(s) into raw/ — add them with: wisewiki.py ingest --all")
            else:
                r = inbox_and_ingest(vault, topic=a.topic, settle=0)
                print(f"added {sum(1 for x in r['sources'] if not x.get('failed'))} source(s) from the inbox")
        elif a.cmd == "retract":
            try:
                r = retract(vault, a.source, apply=a.apply)
            except ValueError as e:
                raise SystemExit(f"✗ {e}")
            if not a.apply:
                print(f"Retracting [[{r['source']}]] would:\n  remove the source page" + (f" and {r['raw']}" if r["raw"] else ""))
                print(f"  remove {len(r['remove'])} page(s) that rest only on it: " + (", ".join(r["remove"]) or "none"))
                print(f"  remove its citation from {len(r['strip'])} page(s): " + (", ".join(r["strip"]) or "none"))
                if r["mentions"]:
                    print(f"  leave {len(r['mentions'])} answer/analysis page(s) that mention it: " + ", ".join(r["mentions"]))
                if r["outputs"]:
                    print(f"  make {len(r['outputs'])} output(s) out of date: " + ", ".join(r["outputs"]))
                print("Run again with --apply to do it (it can be undone).")
        elif a.cmd == "hooks":
            sts = hooks_status(vault)
            if a.action == "list" or not sts:
                print(f"hook scripts in {vault.root / '.wisewiki' / 'hooks'} (events: {', '.join(HOOK_EVENTS)}):")
                for h in sts:
                    print(f"  {'✓ enabled ' if h['enabled'] else '⚠ CHANGED ' if h['changed'] else '  off     '} {h['event']:14s} {h['script']}")
                if not sts:
                    print("  (none) — add e.g. post-ingest.py; it gets the run as JSON on stdin")
            else:
                pick = [h for h in sts if not a.scripts or h["script"] in a.scripts]
                if a.action == "enable":
                    for h in pick:
                        f = vault.root / ".wisewiki" / "hooks" / h["script"]
                        print(f"── {h['script']} ({h['event']}) ──\n" + f.read_text("utf8", errors="replace")[:1500])
                    if not a.yes and input(f"Run these {len(pick)} script(s) automatically from now on? [y/N] ").strip().lower() not in ("y", "yes"):
                        raise SystemExit("not enabled")
                done = hooks_set(vault, [h["script"] for h in pick], a.action == "enable")
                print(f"{a.action}d: " + (", ".join(done) or "nothing"))
        elif a.cmd == "output":
            try:
                if a.to_nb:
                    vault = Library().vault(a.to_nb)
                r = make_output(vault, a.kind or "", " ".join(a.subject), a.topic, rebuild=a.rebuild, from_notebooks=a.from_nb)
            except ValueError as e:
                raise SystemExit(f"✗ {e}")
            for c in r["checks"]:
                print(f"  {'✓' if c['ok'] else '⚠'} {c['check']}" + (f" — {c['detail']}" if c["detail"] else ""))
            print(f"filed as [[{r['title']}]]  — undo with: wisewiki.py undo {r['run']}")
        elif a.cmd == "lint":
            lint(vault, a.fix, a.llm is not None, llm=a.llm or None)
        elif a.cmd == "serve":
            serve(vault, a.port, not a.no_browser, a.auto)
        elif a.cmd == "topics":
            for t, n in topics(vault).items():
                print(f"{n:4d}  {t}")
        elif a.cmd == "reindex":
            vault.rebuild_index()
            print("index rebuilt")
            if SearchIndex.available():
                n, _ = SearchIndex(vault).sync(rebuild=True)
                print(f"search index rebuilt: {n} files")
                if a.embed:
                    if not vault.config().get("embed_model"):
                        raise SystemExit('no embedding model set — e.g. "embed_model": "nomic-embed-text" in wisewiki.json')
                    try:
                        print(f"embedded {SearchIndex(vault).sync_vectors(log=print)} pages")
                    except LLMError as e:
                        raise SystemExit(f"✗ {e}")
        elif a.cmd == "links":
            q = list_proposals(vault)
            if a.action == "list":
                for k, x in enumerate(q, 1):
                    print(f"{k:3d}. {x['from']} —{x['type']}→ {x['to']}   ({x['confidence']}; evidence: {x.get('evidence') or '—'})"
                          + (f"\n       {x['reason']}" if x.get("reason") else ""))
                print(f"{len(q)} waiting" + (" — accept with: wisewiki.py links accept 1 3   (or all)" if q else ""))
            else:
                pick = q if a.which == ["all"] else [q[int(n) - 1] for n in a.which if n.isdigit() and 0 < int(n) <= len(q)]
                if not pick:
                    raise SystemExit("nothing selected — give numbers from `links list`, or all")
                for x in pick:
                    r = decide_proposal(vault, x["run"], x["idx"], a.action == "accept")
                    print(f"{r['status']:9s} {x['from']} —{x['type']}→ {x['to']}" + (f"  ({r['why']})" if r.get("why") else ""))
        elif a.cmd == "runs":
            for r in list_runs(vault, 30):
                res = r.get("result") or {}
                mark = {"checked": "✓", "failed-checks": "✗", "undone": "↩", "error": "!"}.get(r["status"], "?")
                print(f"{mark} {r['id']}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['started']))}  {r['label'][:48]:48s} "
                      f"{len(res.get('created') or [])} new, {len(res.get('updated') or [])} updated"
                      + (f", {r['failed_checks']} check(s) failed" if r["failed_checks"] else "") + ("  (undone)" if r["status"] == "undone" else ""))
        elif a.cmd == "undo":
            rid = a.run
            if rid == "last":
                live = [r for r in list_runs(vault) if r["status"] != "undone"]
                if not live:
                    raise SystemExit("no run to undo")
                rid = live[0]["id"]
            try:
                r = undo_run(vault, rid, a.force)
            except ValueError as e:
                raise SystemExit(f"✗ {e}")
            if not r["ok"]:
                raise SystemExit(f"✗ {r['message']}\n  " + "\n  ".join(r["conflicts"]) + "\nRun again with --force to undo anyway.")
        elif a.cmd == "search":
            if not SearchIndex.available():
                raise SystemExit("this Python's SQLite has no FTS5; search falls back to keyword scoring inside `query`")
            hits = SearchIndex(vault).search(" ".join(a.terms), n=a.n, kinds=("page", "raw") if a.raw else ("page",),
                                             topic=a.topic, snippets=True)
            for h in hits:
                snip = re.sub(r"\s+", " ", h["snippet"])[:150]
                print(f"{h['score']:8.3g}  {h['title']}  ({h['path']})\n         {snip}")
            if not hits:
                print("no matches")
        elif a.cmd == "providers":
            cfg = vault.config()
            provs = providers(cfg, vault)
            print("providers:")
            for name, pv in provs.items():
                where = "cloud" if pv["cloud"] else "local"
                key = ("" if not pv["cloud"] else ("  key ✓" if pv.get("api_key") else f"  key ✗ (set {pv.get('api_key_env')})"))
                print(f"  {name:8s} {where:5s}  {pv['backend']:9s} {pv['model']}{key}")
            prof = cfg.get("profile") or "custom"
            print(f"profile: {prof} — {PROFILES.get(prof, 'your own profile')}")
            if prof in ("auto", "hybrid", "cloud"):
                print(f"cloud provider for this profile: {cfg.get('cloud_provider') or 'claude'}  (change: use {prof} --cloud NAME)")
            cap = cfg.get("max_cloud_usd_per_run") or 0
            print(f"spend cap per run: {'$%.2f' % cap if cap else 'none'}   fallback to local: {cfg.get('fallback_to_local', True)}")
            print("routing (task → provider):")
            for t, v in profile_routing(cfg).items():
                print(f"  {t:8s} → {describe_route(v)}")
            print("switch with: wisewiki.py use local|auto|hybrid|cloud   ·   one run: --llm NAME")
            if cfg.get("private_topics"):
                print("private topics (always local): " + ", ".join(cfg["private_topics"]))
        elif a.cmd == "provider":
            if a.pcmd == "list":
                for r in provider_listing(vault):
                    key = "" if not r["cloud"] else ("  key ✓" if r["key"] else f"  key ✗ ({r['key_env']})")
                    star = "  ← default local" if r.get("is_default_local") else ""
                    print(f"  {r['name']:12s} {'cloud' if r['cloud'] else 'local':5s}  {r['label'][:22]:22s} {r['base_url'][:40]:40s} "
                          f"{r['model'] or '(no model)'}{key}{star}")
            elif a.pcmd == "templates":
                for k, v in PROVIDER_TEMPLATES.items():
                    print(f"  {k:11s} {v['kind']:5s}  {v['label'][:34]:34s} {v['base_url'] or '(you give the URL)'}")
                print("add one with: wisewiki.py provider add NAME --template ID [--url …] [--model …] [--key]")
            else:
                fields = {k: getattr(a, k) for k in ("base_url", "model", "backend", "api_key_env", "label", "max_source_chars", "cloud")
                          if getattr(a, k, None) is not None}
                try:
                    if a.pcmd == "add":
                        tpl = a.template or (a.name if a.name in PROVIDER_TEMPLATES else "custom")
                        name = add_provider(vault, a.name, tpl, fields)
                        pv = providers(vault.config(), vault)[name]
                        print(f"added {name}: {pv.get('label', '')} · {pv['base_url']} · {pv['model'] or '(no model yet)'}"
                              f" · {'cloud' if pv['cloud'] else 'local'}")
                        if a.key and pv.get("api_key_env"):
                            save_secret(vault, pv["api_key_env"], getpass.getpass(f"{pv['api_key_env']}: "))
                            print("key saved")
                        if not pv["model"]:
                            print(f"pick a model:  wisewiki.py models {name}   then   wisewiki.py provider set {name} --model ID")
                        print(f"check it:      wisewiki.py test {name}")
                    elif a.pcmd == "set":
                        update_provider(vault, a.name, fields)
                        print(f"updated {a.name}")
                    elif a.pcmd == "remove":
                        r = remove_provider(vault, a.name, a.forget_key)
                        print(f"removed {a.name}" + (f"; changed: {', '.join(r['changed'])}" if r["changed"] else "")
                              + ("; key deleted" if r["key_forgotten"] else ""))
                    elif a.pcmd == "use-local":
                        use_local_provider(vault, a.name)
                        c = vault.config()
                        print(f"default local model is now {a.name}: {c['base_url']} · {c['model']}")
                except ValueError as e:
                    raise SystemExit(f"✗ {e}")
        elif a.cmd == "use":
            upd = {"profile": a.profile}
            if a.cloud:
                if a.cloud not in providers(vault.config(), vault):
                    raise SystemExit(f"unknown provider {a.cloud}")
                upd["cloud_provider"] = a.cloud
            if a.cap is not None:
                upd["max_cloud_usd_per_run"] = a.cap
            try:
                save_config(vault, upd)
            except ValueError as e:
                raise SystemExit(str(e))
            cfg = vault.config()
            print(f"profile → {a.profile}: {PROFILES.get(a.profile, 'your own profile')}")
            for t, v in profile_routing(cfg).items():
                print(f"  {t:8s} → {describe_route(v)}")
            missing = {str(x).replace('auto:', '') for v in profile_routing(cfg).values() for x in (v if isinstance(v, list) else [v])} - {"local"}
            provs = providers(cfg, vault)
            for m in sorted(missing):
                if m in provs and provs[m]["cloud"] and not provs[m].get("api_key"):
                    print(f"⚠ {m} has no API key yet — run: wisewiki.py key {m}   (until then those steps run locally)")
        elif a.cmd == "models":
            provs = providers(vault.config(), vault)
            if a.provider not in provs:
                raise SystemExit(f"unknown provider {a.provider}")
            cur = provs[a.provider]["model"]
            for m in list_models(provs[a.provider]):
                print(("* " if m == cur else "  ") + m)
        elif a.cmd == "set-model":
            if a.provider == "local":
                save_config(vault, {"model": a.model})
            else:
                save_config(vault, {"providers": {a.provider: {"model": a.model}}})
            print(f"{a.provider} → {a.model}")
        elif a.cmd == "key":
            provs = providers(vault.config(), vault)
            pv = provs.get(a.provider)
            if not pv and (SEARCH_PROVIDERS.get(a.provider) or {}).get("key_env"):     # brave / tavily search keys
                pv = {"api_key_env": SEARCH_PROVIDERS[a.provider]["key_env"]}
            if not pv or not pv.get("api_key_env"):
                raise SystemExit(f"{a.provider} has no api_key_env configured")
            if a.remove:
                save_secret(vault, pv["api_key_env"], "")
                print(f"removed {pv['api_key_env']} from {(vault.library.home if vault.library else vault.root) / '.secrets.json'}")
            else:
                import getpass
                save_secret(vault, pv["api_key_env"], getpass.getpass(f"{pv['api_key_env']}: "))
                print(f"saved to {(vault.library.home if vault.library else vault.root) / '.secrets.json'} (git-ignored). Check it with: wisewiki.py test {a.provider}")
        elif a.cmd == "topic":
            try:
                if a.tcmd == "rename":
                    rename_topic(vault, a.topic, a.new_name)
                elif a.tcmd == "untag":
                    untag_topic(vault, a.topic)
                elif a.tcmd == "delete":
                    if not a.yes:
                        pl = plan_topic_delete(vault, a.topic)
                        print(f"Deleting topic '{pl['topic']}' would move to trash:")
                        print(f"  {len(pl['delete'])} pages: " + ", ".join(pl["delete"][:12]) + (" …" if len(pl["delete"]) > 12 else ""))
                        print(f"  {len(pl['raws'])} raw sources: " + ", ".join(pl["raws"][:6]) + (" …" if len(pl["raws"]) > 6 else ""))
                        print(f"and keep (untagged) {len(pl['keep'])} shared pages; clean source links on {len(pl['cleaned'])} others.")
                        print(f"Run again with --yes to do it. Everything can be restored from the trash.")
                    else:
                        delete_topic(vault, a.topic)
                elif a.tcmd == "move":
                    if not lib:
                        raise SystemExit("moving needs the notebook library (don't use --vault)")
                    if not topic_members(vault, a.topic)[0]:
                        raise SystemExit(f"no pages tagged '{a.topic}' in this notebook")
                    try:
                        dest = lib.vault(a.to)
                    except ValueError:
                        dest = lib.vault(lib.create(a.to, template=vault))
                        print(f"created notebook '{a.to}'")
                    move_topic(vault, a.topic, dest, copy=a.copy, reingest=a.reingest, llm=a.llm)
            except ValueError as e:
                raise SystemExit(str(e))
        elif a.cmd == "trash":
            if a.action == "list":
                items = list_trash(vault)
                if not items:
                    print("trash is empty")
                for it in items:
                    print(f"  {it['id']}  {it['ts']}  {it['label']}  ({len(it['files'])} files)")
            elif a.action == "restore":
                if not a.id:
                    raise SystemExit("which one? wisewiki.py trash list")
                try:
                    r = restore_trash(vault, a.id)
                except FileNotFoundError:
                    raise SystemExit(f"no trash item '{a.id}' — see: wisewiki.py trash")
                print(f"restored {len(r['restored'])} files" + (f"; {len(r['skipped'])} skipped (a file with that name exists)" if r["skipped"] else ""))
            else:
                what = f"trash item {a.id}" if a.id else "the whole trash"
                if input(f"Permanently delete {what}? This cannot be undone. Type yes: ").strip().lower() == "yes":
                    print(f"emptied {empty_trash(vault, a.id)} item(s)")
        elif a.cmd == "usage":
            if a.csv:
                Path(a.csv).write_text(usage_csv(vault, a.period), "utf8")
                print(f"wrote {a.csv}")
                return
            u = usage_summary(vault, a.period)
            t = u["total"]
            print(f"usage — {a.period}" + (f" since {u['since'][:10]}" if u["since"] else ""))
            print(f"  {t['calls']:,} calls · {t['in']:,} in / {t['out']:,} out tokens · ${t['usd']:.4f} cloud cost"
                  f" · {u['cloud_share']:.0%} of tokens in the cloud")
            for per, label in (("day", "today"), ("month", "this month")):
                bs = u["budget"][per]
                if bs["limit"]:
                    print(f"  budget {label}: ${bs['spent']:.2f} of ${bs['limit']:.2f} ({bs['pct']:.0%})" + ("  ⚠ reached — cloud paused" if bs["over"] else ""))
            def table(title, rows):
                if not rows:
                    return
                print(f"\n{title}")
                for k, v in sorted(rows.items(), key=lambda kv: -kv[1]["usd"] - kv[1]["in"] / 1e9):
                    extra = f"  ({v['unpriced']} unpriced)" if v.get("unpriced") else ""
                    print(f"  {k:38s} {v['calls']:5d} calls {v['in']:>11,} in {v['out']:>10,} out  ${v['usd']:.4f}{extra}")
            table("by provider · model", u["by_model"])
            table("by step", u["by_task"])
            table("by operation", u["by_op"])
            if u["runs"]:
                print(f"\nrecent runs")
                for r in u["runs"][:a.runs]:
                    print(f"  {r['ts'][:16].replace('T', ' ')}  {r['op']:7s} ${r['usd']:.4f}  {r['in'] + r['out']:>9,} tok  "
                          f"{','.join(r['providers']):14s} {r['label'][:50]}")
        elif a.cmd == "budget":
            cur = json.loads(json.dumps(vault.config().get("budget") or {}))
            if a.search:
                lim = dict((cur.get("search") or {}).get(a.search) or {})
                if a.clear:
                    lim = {}
                for k, v in (("daily_searches", a.daily_searches), ("monthly_searches", a.monthly_searches),
                             ("daily_usd", a.daily_usd), ("monthly_usd", a.monthly_usd)):
                    if v is not None:
                        lim[k] = v
                cur.setdefault("search", {})[a.search] = lim
            else:
                if a.clear:
                    cur = {"search": cur["search"]} if cur.get("search") else {}
                for k, v in (("daily_usd", a.daily), ("monthly_usd", a.monthly), ("warn_at", a.warn)):
                    if v is not None:
                        cur[k] = v
            save_config(vault, {"budget": cur})
            bs = budget_status(vault)
            for per, label in (("day", "daily"), ("month", "monthly")):
                lim = bs[per]["limit"]
                print(f"{label:8s} {'$%.2f' % lim if lim else 'no limit':>10}   spent ${bs[per]['spent']:.4f}")
            print(f"warn at  {bs['warn_at']:.0%}")
            for name, ss in search_usage(vault).items():
                if name == "searxng" and not ss["limits"]:
                    continue
                lims = ", ".join(_limit_text(name, r).split(": ", 1)[1] for r in ss["checks"]) or "no search limits"
                print(f"{name:8s} today {ss['today']['searches']} searches ${ss['today']['usd']:.3f} · month "
                      f"{ss['month']['searches']} searches ${ss['month']['usd']:.3f} · {lims}")
        elif a.cmd == "price":
            prices = dict(vault.config().get("prices") or {})
            prices[a.model] = [a.input, a.output]
            save_config(vault, {"prices": prices})
            print(f"{a.model}: ${a.input}/M in, ${a.output}/M out")
        elif a.cmd == "test":
            provs = providers(vault.config(), vault)
            if a.provider not in provs:
                raise SystemExit(f"unknown provider {a.provider}")
            r = test_provider(provs[a.provider], vault)
            print(f"✓ {a.provider} ({provs[a.provider]['model']}) answered {r['reply']!r} in {r['seconds']}s")
        elif a.cmd == "status":
            cfg = vault.config()
            ok, info = LLM(providers(cfg, vault)["local"]).ping()
            print(f"vault:   {vault.root}\nbackend: {cfg['backend']} @ {cfg['base_url']}\nmodel:   {cfg['model']}")
            print(f"llm:     {'reachable' if ok else 'NOT reachable'} — {info if not ok else ', '.join(map(str, info[:12]))}")
            print(f"profile: {cfg.get('profile') or 'custom'}  (wisewiki.py providers for routing details)")
            eng = ocr_engine(cfg, vault)
            try:
                import pypdf  # noqa: F401
                pdf = "pypdf ✓"
            except ImportError:
                pdf = "pypdf missing (pip install pypdf)"
            print(f"readers: md, txt, html, csv, json, docx, pptx, xlsx, epub · pdf: {pdf} · OCR: {eng or 'none (install tesseract or set ocr_provider)'}")
            print(f"pages:   {len(vault.page_meta_all())}")
            if SearchIndex.available() and cfg.get("search_index", True):
                n, _ = SearchIndex(vault).sync()
                emb = cfg.get("embed_model")
                print(f"search:  {SearchIndex(vault).stats()['docs']} files in the full-text index (SQLite FTS5, BM25)"
                      + (f" · meaning-based: {SearchIndex(vault).vector_count()} pages embedded with {emb}" if emb else " · meaning-based search off (set embed_model)"))
            pend = vault.pending_raws()
            print(f"pending: {len(pend)}" + ("".join(f"\n  - {p.relative_to(vault.root)}" for p in pend)))
    except LLMError as e:
        raise SystemExit(f"✗ {e}")
