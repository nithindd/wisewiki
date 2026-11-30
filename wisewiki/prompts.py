"""wisewiki.prompts: Prompts for planning, writing, answering, relating and linting."""


# ───────────────────────────── prompts ─────────────────────────────

SYS_EDITOR = ("You are the meticulous editor of a personal knowledge-base wiki written in Obsidian-flavoured markdown. "
              "You integrate new sources into existing pages, cross-reference with [[wikilinks]], flag contradictions, "
              "and never invent facts that are not in the material you are given.")

PLAN_PROMPT = """A new source has been added to the wiki. Plan how to integrate it.

WIKI CONVENTIONS:
{schema}

CURRENT INDEX OF EXISTING PAGES:
{index}

NEW SOURCE (file: {name}):
\"\"\"
{text}
\"\"\"
{topic_note}
Reply with ONLY a JSON object of this shape:
{{
  "source_title": "short descriptive title of this source",
  "source_summary": "one sentence summary of the source",
  "pages": [
    {{"title": "Page Title", "type": "entity", "summary": "one sentence: what this page is about", "reason": "what this source adds"}}
  ]
}}

Rules:
- "pages" lists the most important entities (type "entity": people, organizations, products, places, works)
  and concepts (type "concept": ideas, methods, topics, events) in the source — at most {max_pages}.
- If a page on that topic already exists in the index, reuse its EXACT title so it is updated, not duplicated.
- Titles are short noun phrases in Title Case without the characters / : # [ ] |.
"""

WRITE_PROMPT = """{mode}

PAGE: "{title}"   (type: {ptype})
What this page is about: {summary}
What the new source adds: {reason}
{topic_note}{existing}
NEW SOURCE — cite it as [[{source_title}]]:
\"\"\"
{text}
\"\"\"

Existing wiki pages you may link to: {titles}
Pages created/updated in this same ingest (link them where relevant): {siblings}

Requirements:
- Output ONLY the markdown body: no YAML frontmatter, no code fences around the whole answer.
- The first line must be: # {title}
- Dense, factual, well organized with ## sections. Use only facts from the source and the existing page.
- Link related pages with [[Exact Title]] wikilinks, using titles from the lists above.
- If the new source contradicts the existing page, keep both claims and add a callout:
  > [!warning] Contradiction
  > ...which sources disagree and how.
- Cite as you write: end every paragraph or bullet that states a fact with a footnote marker such as [^1], and
  define each marker once at the very end as `[^1]: [[Source Title]]` — only source pages: [[{source_title}]] or
  sources the page already cites. Keep the existing footnotes for facts you keep.
- Dated events: if the sources give dates for events about this subject (founded, released, published, elected,
  acquired, died…), add a "## Timeline" section before "## Sources", one bullet per event, oldest first:
  `- 2023-04-04: what happened[^1]` (write 2023 or 2023-04 when the day or month is not given). Only dates stated
  in the sources — never guess. Keep the existing Timeline lines.
- End with a "## Sources" section listing [[{source_title}]] plus any sources already listed on the page.
"""

SOURCE_PROMPT = """Write the summary page for a newly ingested source.

PAGE: "{title}"   (type: source, original file: {raw})

SOURCE:
\"\"\"
{text}
\"\"\"

Pages created/updated from this source (link every one of them): {siblings}
Other existing wiki pages you may link to: {titles}

Requirements:
- Output ONLY the markdown body: no YAML frontmatter, no code fences around the whole answer.
- The first line must be: # {title}
- Sections: "## Summary" (a short paragraph), "## Key points" (bullets), "## Details" (the important facts, figures,
  names and arguments, organized), "## Related pages" (bullet list of [[wikilinks]]).
- Use only information from the source.
"""

CONDENSE_PROMPT = """Extract dense notes from this part ({i}/{n}) of a longer document. Preserve every important fact,
name, number, date, definition, claim and argument. Use terse markdown bullets under short headings. No commentary.

\"\"\"
{text}
\"\"\"
"""

SELECT_PROMPT = """Question: {question}

WIKI INDEX:
{index}

Likely relevant by keyword search: {hits}
{topic_note}
Which wiki pages should be read to answer the question? Reply with ONLY a JSON object:
{{"pages": ["Exact Title", ...], "answer_title": "short Title Case title for a page saving this answer"}}
Choose at most {k} pages, using exact titles from the index.
"""

RELATE_PROMPT = """You are linking pages of a personal wiki with TYPED relationships, based on one source that was just added.

Allowed relationship types (use exactly these names; read "FROM <type> TO"):
{types}

The new source page is [[{source}]]. Pages written or updated from it:
{touched}

Other existing pages that may be related:
{neighbours}

Propose up to {k} relationships a careful reader would find genuinely useful. Rules:
- Every relationship must be supported by the source excerpt below.
- At least one end must be the source page or one of the pages written from it.
- Use exact page titles from the lists above. Never link a page to itself.
- Prefer specific types over "mentions"; skip weak or obvious links.

Return ONLY JSON: {{"relations": [{{"from": "Page A", "type": "supports", "to": "Page B", "reason": "one short sentence", "confidence": "high|medium|low"}}]}}

SOURCE EXCERPT:
{text}
"""


ANSWER_PROMPT = """Answer the question using the wiki pages below. Cite pages inline with [[Page Title]] wikilinks.
Page headers show a confidence level computed from how many sources back each page; when an answer rests on a
low-confidence page, say so.
If the wiki does not contain the answer, say so plainly and suggest what source to add. Be well structured
(markdown headings, bullets or a table where it helps) and concise.

QUESTION: {question}

WIKI PAGES:
{pages}
"""

LINT_PROMPT = """You are health-checking a personal wiki. Below is its index (every page with a one-line summary)
followed by excerpts of the pages.

{index}

EXCERPTS:
{excerpts}

Write a markdown report with these sections:
## Possible contradictions   (claims that disagree between pages; cite with [[wikilinks]])
## Stale or thin pages        (pages that look incomplete or outdated)
## Missing pages               (important concepts/entities that are mentioned but deserve their own page)
## Missing connections         (pages that should link to each other)
## Questions worth investigating
## Sources to look for next
Be specific and brief. Use only what you see.
"""
