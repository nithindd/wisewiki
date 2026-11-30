---
title: "LLM Wiki"
type: concept
sources: ["LLM Wiki Pattern"]
summary: "A persistent wiki of markdown files compiled from sources"
created: 2026-11-29
updated: 2026-11-29
---

# LLM Wiki

The LLM Wiki pattern describes a way of building a personal knowledge base with a large language model, popularised by [[Andrej Karpathy]] in April 2026 in a post called "LLM Knowledge Bases" and a follow-up GitHub gist, "LLM Wiki" [[LLM Wiki Pattern]].

## The Problem with Plain Retrieval
Typical document chat and retrieval-augmented generation (RAG) re-discover knowledge from scratch on every question: chunks are fetched, stitched together and thrown away. Nothing accumulates [[LLM Wiki Pattern]].

## The Idea
Instead of retrieving from raw documents at query time, the LLM incrementally compiles sources into a persistent wiki of markdown files: a summary page per source, pages for entities and concepts, cross-references via wikilinks, and an index [[LLM Wiki Pattern]].

## Three Layers
1. Raw sources — immutable documents the human curates [[LLM Wiki Pattern]].
2. The wiki — markdown pages that the LLM writes and maintains [[LLM Wiki Pattern]].
3. The schema — a file such as AGENTS.md or CLAUDE.md that tells the agent the conventions and workflows [[LLM Wiki Pattern]].

## Operations
- Ingest: process a new source into the wiki [[LLM Wiki Pattern]].
- Query: answer questions against the wiki and file valuable answers back in, so explorations compound [[LLM Wiki Pattern]].
- Lint: periodically health-check the wiki for contradictions, stale claims, orphan pages and missing links [[LLM Wiki Pattern]].

## Tools
Obsidian is used as the viewer — Karpathy's phrase is that Obsidian is the IDE, the LLM is the programmer and the wiki is the codebase [[LLM Wiki Pattern]].

## Why it Works
Humans abandon wikis because the bookkeeping — updating cross-references, keeping summaries current — grows faster than the value. LLMs do not get bored of bookkeeping, so the maintenance cost drops to near zero [[LLM Wiki Pattern]].

## Timeline

- 2026-04: [[Andrej Karpathy]] popularised the LLM Wiki pattern in a post called "LLM Knowledge Bases" and a follow-up GitHub gist, "LLM Wiki" [[LLM Wiki Pattern]].[^1]

## Sources
- [[LLM Wiki Pattern]]: The LLM Wiki pattern — notes
- [[LLM Knowledge Bases]]: LLM Knowledge Bases
- [[Andrej Karpathy]]: Andrej Karpathy
- [[Ingest]]: Ingest
- [[Query]]: Query
- [[Lint]]: Lint
- [[Obsidian]]: Obsidian

[^1]: [[LLM Wiki Pattern]]
