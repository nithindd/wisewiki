---
title: "Andrej Karpathy"
type: entity
sources: ["LLM Wiki Pattern"]
summary: "A researcher who popularised the LLM wiki pattern"
created: 2026-11-29
updated: 2026-11-29
---

# Andrej Karpathy

## Background

Andrej Karpathy is a researcher who popularized the LLM wiki pattern. [^1]

## Contributions

Karpathy introduced the LLM wiki pattern in April 2026 in a post called "LLM Knowledge Bases" and a follow-up GitHub gist, "LLM Wiki". [^2]

## Work

The LLM wiki pattern involves incrementally compiling sources into a persistent wiki of markdown files, which is maintained by the LLM. [^1] This approach has three layers:

*   Raw sources: immutable documents curated by humans
*   The wiki: markdown pages written and maintained by the LLM
*   The schema: a file that tells the agent the conventions and workflows [^1]

## Operations

The LLM wiki pattern involves three main operations:

*   Ingest: processing a new source into the wiki
*   Query: answering questions against the wiki and filing valuable answers back in
*   Lint: periodically health-checking the wiki for contradictions, stale claims, orphan pages, and missing links [^1]

## Tools

Obsidian is used as the viewer for the LLM wiki, with Karpathy describing it as the IDE, the LLM as the programmer, and the wiki as the codebase. [^3]

## Timeline

- 2026-04: Karpathy introduced the LLM wiki pattern in a post called "LLM Knowledge Bases" and a follow-up GitHub gist, "LLM Wiki" [^2]

## Sources

*   [[LLM Wiki Pattern]]

[^1]: [[LLM Wiki Pattern]]
[^2]: [[LLM Knowledge Bases]], [[LLM Wiki]]
[^3]: [[Obsidian]]
