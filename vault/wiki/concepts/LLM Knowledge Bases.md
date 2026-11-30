---
title: "LLM Knowledge Bases"
type: concept
sources: ["LLM Wiki Pattern"]
summary: "A way of building a personal knowledge base with a large language model"
created: 2026-11-29
updated: 2026-11-29
---

# LLM Knowledge Bases

## The Problem with Plain Retrieval
Typical document chat and retrieval-augmented generation (RAG) re-discover knowledge from scratch on every question: chunks are fetched, stitched together and thrown away. Nothing accumulates.[^1]

## The Idea
Instead of retrieving from raw documents at query time, the LLM incrementally compiles sources into a persistent wiki of markdown files: a summary page per source, pages for entities and concepts, cross-references via wikilinks, and an index.[^1]

## Three Layers
1. Raw sources — immutable documents the human curates.[^1]
2. The wiki — markdown pages that the LLM writes and maintains.[^1]
3. The schema — a file such as AGENTS.md or CLAUDE.md that tells the agent the conventions and workflows.[^1]

## Operations
- Ingest: process a new source into the wiki.[^1]
- Query: answer questions against the wiki and file valuable answers back in, so explorations compound.[^1]
- Lint: periodically health-check the wiki for contradictions, stale claims, orphan pages and missing links.[^1]

## Tools
Obsidian is used as the viewer — Karpathy's phrase is that Obsidian is the IDE, the LLM is the programmer and the wiki is the codebase.[^1] Its graph view shows how pages connect. At modest scale (around a hundred articles) the index file is enough for navigation, without embeddings or a vector database.[^1]

## Why it Works
Humans abandon wikis because the bookkeeping — updating cross-references, keeping summaries current — grows faster than the value. LLMs do not get bored of bookkeeping, so the maintenance cost drops to near zero.[^1]

## Timeline

- 2026-04: Andrej Karpathy popularized the concept of LLM Knowledge Bases in a post called "LLM Knowledge Bases" and a follow-up GitHub gist, "LLM Wiki".[^1]

## Sources
- [[LLM Wiki Pattern]]
- [[Andrej Karpathy]]
- [[LLM Wiki]]
- [[Ingest]]
- [[Query]]
- [[Lint]]
- [[Obsidian]]

[^1]: [[LLM Wiki Pattern]]
