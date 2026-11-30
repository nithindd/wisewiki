---
title: "Query"
type: concept
sources: ["LLM Wiki Pattern"]
summary: "The process of answering questions against the wiki"
created: 2026-11-29
updated: 2026-11-29
---

# Query

The process of answering questions against the wiki is referred to as a query. This is one of the operations described in the LLM Wiki pattern.

## Definition

A query is the process of retrieving information from the wiki to answer a question. This is in contrast to the traditional approach of retrieving information from raw documents at query time, which can lead to redundant processing and a lack of accumulated knowledge.

## Relationship to the LLM Wiki pattern

The LLM Wiki pattern describes a system for building a personal knowledge base with a large language model. The query operation is one of the key components of this system, allowing the model to answer questions against the wiki and update the knowledge base accordingly.

## Comparison to traditional retrieval methods

Traditional retrieval methods, such as document chat and retrieval-augmented generation (RAG), can lead to redundant processing and a lack of accumulated knowledge. In contrast, the LLM Wiki pattern uses a persistent wiki of markdown files, which can be updated incrementally as new sources are ingested.

## Tools

Obsidian is used as the viewer for the wiki, and its graph view shows how pages connect. This allows for easy navigation and updating of the knowledge base.

## Timeline

- 2026-04: Andrej Karpathy popularized the LLM Wiki pattern in a post called "LLM Knowledge Bases" and a follow-up GitHub gist, "LLM Wiki" [^1].

## Sources

* [[LLM Wiki Pattern]]
* [[LLM Knowledge Bases]]
* [[Andrej Karpathy]]
* [[LLM Wiki]]
* [[Ingest]]
* [[Lint]]
* [[Obsidian]]

[^1]: [[LLM Wiki Pattern]]
