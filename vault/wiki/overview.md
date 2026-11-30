---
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
