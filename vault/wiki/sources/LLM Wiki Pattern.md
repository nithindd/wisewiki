---
title: "LLM Wiki Pattern"
type: source
summary: "Notes on building a personal knowledge base with a large language model, popularised by Andrej Karpathy"
raw: "raw/llm-wiki-pattern.md"
ingested: 2026-11-29
topics: []
created: 2026-11-29
relations: [{"type": "defines", "to": "LLM Knowledge Bases", "evidence": "LLM Wiki Pattern", "confidence": "high"}, {"type": "extends", "to": "LLM Wiki", "evidence": "LLM Wiki Pattern", "confidence": "high"}, {"type": "uses", "to": "Obsidian", "evidence": "LLM Wiki Pattern", "confidence": "high"}, {"type": "supports", "to": "Ingest", "evidence": "LLM Wiki Pattern", "confidence": "high"}, {"type": "supports", "to": "Query", "evidence": "LLM Wiki Pattern", "confidence": "high"}, {"type": "supports", "to": "Lint", "evidence": "LLM Wiki Pattern", "confidence": "high"}, {"type": "extends", "to": "Andrej Karpathy", "evidence": "LLM Wiki Pattern", "confidence": "high"}, {"type": "evaluates", "to": "Obsidian", "evidence": "LLM Wiki Pattern", "confidence": "medium"}]
updated: 2026-11-29
---

# LLM Wiki Pattern

Here is the summary page for the newly ingested source:

# LLM Wiki Pattern

## Summary
The LLM Wiki pattern is a method for building a personal knowledge base with a large language model, popularized by Andrej Karpathy in 2026. It involves incrementally compiling sources into a persistent wiki of markdown files, which can be updated and maintained with minimal effort.

## Key points
* The LLM Wiki pattern addresses the problem of plain retrieval, where knowledge is re-discovered from scratch on every question.
* The method involves three layers: raw sources, the wiki, and the schema.
* The wiki is maintained by the LLM, which updates relevant pages and notes contradictions.
* The schema defines the conventions and workflows for the wiki.

## Details
* The LLM Wiki pattern was introduced by Andrej Karpathy in a post called "LLM Knowledge Bases" and a follow-up GitHub gist, "LLM Wiki".
* The method uses Obsidian as the viewer, which provides a graph view of the wiki's connections.
* At modest scale, the index file is sufficient for navigation, without the need for embeddings or a vector database.
* Karpathy reported a research wiki growing to roughly 100 articles and 400,000 words.

## Related pages
* [[LLM Knowledge Bases]]
* [[Andrej Karpathy]]
* [[LLM Wiki]]
* [[Ingest]]
* [[Query]]
* [[Lint]]
* [[Obsidian]]
