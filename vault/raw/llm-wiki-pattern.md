# The LLM Wiki pattern — notes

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
