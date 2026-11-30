"""wisewiki.answering: Answering questions from the wiki."""

from .config import SPECIAL, WIKILINK_RE
from .util import clean_body, clean_title, links_in, stamp
from .metering import record_page_usage
from .routing import Router
from .privacy import private_titles, public_index_text
from .prompts import ANSWER_PROMPT, SELECT_PROMPT, SYS_EDITOR
from .search import keyword_hits
from .quality import contradicted_titles, page_confidence
from .hooks import _post_hook
from .topic_ops import update_topic_hub
from .util import VaultService


class Answerer(VaultService):
    """Answers questions from the wiki and files good answers back as pages.

    Get one with vault.answerer; the module-level functions below do the same for code written before the package."""

    def relevant_index(self, text, cfg, public=False, limit=9000):
        """index.md for a prompt. When the whole catalog is too long (hundreds of pages), keep the lines for
        the pages most relevant to `text` (search index) instead of cutting the catalog off alphabetically."""
        vault = self.vault
        full = public_index_text(vault, cfg, limit=10 ** 9) if public else vault.index_text(limit=10 ** 9)
        if len(full) <= limit:
            return full
        hits = keyword_hits(vault, text[:4000], n=200, graph=False)
        lines = full.splitlines()
        by_title = {}
        for i, l in enumerate(lines):
            m = WIKILINK_RE.search(l)
            if m:
                by_title.setdefault(clean_title(m.group(1)).lower(), i)
        keep, size = [], 0
        for h in hits:
            i = by_title.get(h.lower())
            if i is not None and i not in keep:
                if size + len(lines[i]) > limit - 300:
                    break
                keep.append(i)
                size += len(lines[i]) + 1
        if len(keep) < 40:                        # few matches: fill up with the rest of the catalog
            for i in sorted(by_title.values()):
                if i not in keep and size + len(lines[i]) <= limit - 300:
                    keep.append(i)
                    size += len(lines[i]) + 1
        total = len(by_title)
        head = (f"(The catalog has {total} pages; showing the {len(keep)} most relevant to this request, best first. "
                f"Use exact titles from this list.)\n")
        return head + "\n".join(lines[i] for i in keep)

    def query(self, question, save=False, log=print, topic=None, llm=None, profile=None, context=None, record=True):
        """Answer a question from the wiki. `context` = earlier turns of the same chat (follow-ups)."""
        vault = self.vault
        cfg = vault.config()
        asked = question
        if context:
            question = f"{asked}\n\n(This is a follow-up. Earlier in this conversation:\n{context[-3000:]})"
        router = Router(vault, override=llm, topic=topic, log=log, profile=profile, op="query", label=question)
        k = int(cfg["max_query_pages"])
        topic = clean_title(topic) if topic else None
        via = {}
        hits = keyword_hits(vault, question, n=max(8, int(cfg["max_query_pages"]) * 2), topic=topic, explain=via)
        log(f"▶ query: {asked}" + (f"  (topic: {topic})" if topic else ""))
        topic_note = ""
        if topic:
            tagged = [pg["title"] for pg in vault.page_meta_all() if topic.lower() in [str(t).lower() for t in (pg["meta"].get("topics") or [])]]
            topic_note = f'Restrict yourself to the topic "{topic}". Pages tagged with it: {", ".join(tagged[:200]) or "(none)"}\n'

        try:
            sel = router.json("select", SYS_EDITOR, SELECT_PROMPT.format(
                question=question, index=self.relevant_index(question, cfg, public=router.is_cloud("select")),
                                                            hits=", ".join(hits) or "(none)", topic_note=topic_note, k=k))
        except Exception as e:
            log(f"  page selection failed ({e}); using keyword search")
            sel = {}
        chosen = []
        for t in list(sel.get("pages") or []) + hits[:3] + hits[3:]:
            p = vault.find(t)
            if p and p.stem.lower() not in SPECIAL and p.stem not in chosen:
                chosen.append(p.stem)
            if len(chosen) >= k:
                break
        log("  reading: " + (", ".join(f"[[{c}]]" for c in chosen) or "(no pages)"))
        via = {c: via[c] for c in chosen if c in via}
        for c, why in via.items():
            log(f"    via the graph: [[{c}]] ({why})")
        router.size = sum(len(vault.read_page(vault.find(c))[1]) for c in chosen)
        if router.is_cloud("answer"):
            hidden = private_titles(vault, cfg)
            dropped = [c for c in chosen if c in hidden]
            chosen = [c for c in chosen if c not in hidden]
            if dropped:
                log(f"  {len(dropped)} private page(s) left out of the cloud request: " + ", ".join(f"[[{d}]]" for d in dropped))
        answerer = router.provs[router.provider_for("answer")]
        budget = max(2000, int(answerer.get("max_source_chars") or cfg["max_source_chars"]) // max(1, len(chosen) or 1))
        blocks, confidence = [], {}
        contra = contradicted_titles(vault.page_meta_all()) if chosen else set()
        for c in chosen:
            meta, body = vault.read_page(vault.find(c))
            conf, why = page_confidence(meta, body, c.lower() in contra, int(cfg.get("stale_days") or 0))
            if conf:
                confidence[c] = conf
            blocks.append(f"=== [[{c}]]" + (f" (confidence: {conf} — {why})" if conf else "") + f" ===\n{body[:budget]}")
        answer = router.chat("answer", SYS_EDITOR, ANSWER_PROMPT.format(question=question, pages="\n\n".join(blocks) or "(the wiki is empty)"))
        saved = None
        if save:
            saved = self.save_answer(asked, answer, chosen, topic, sel.get("answer_title"))
            log(f"✓ answer filed as [[{saved}]]")
        usage = router.report()
        if usage:
            log(f"  {usage}")
        cited = []
        for l in links_in(answer):
            p_ = vault.find(clean_title(l))
            if p_ and p_.stem not in cited and p_.stem.lower() not in SPECIAL:
                cited.append(p_.stem)
        unread = [c for c in cited if c not in chosen]
        if unread:
            log(f"  ⚠ the answer cites {len(unread)} page(s) it was not given: " + ", ".join(f"[[{c}]]" for c in unread))
        if record:
            record_page_usage(vault, asked, chosen, cited)
        out = {"answer": answer, "pages": chosen, "saved": saved, "usage": usage, "title": sel.get("answer_title") or "",
               "confidence": confidence, "cited": cited, "cited_unread": unread, "via": via}
        _post_hook(vault, "post-query", {"question": asked, **out}, log)
        return out

    def save_answer(self, question, answer, chosen, topic=None, title=None):
        """File an answer into the wiki as an analysis page. Returns its title."""
        vault = self.vault
        title = clean_title(title or ("Q " + question[:70]))
        if vault.find(title):
            title = clean_title(f"{title} {stamp().replace(':', '')}")
        body = f"# {title}\n\n> [!question] {question}\n\n{clean_body(answer, title).split(chr(10), 1)[-1].strip()}\n\n## Pages consulted\n" + \
               "\n".join(f"- [[{c}]]" for c in chosen)
        vault.write_page(title, "analysis", body, {"summary": f"Answer to: {question[:140]}", "question": question,
                                                     "sources": list(chosen), "topics": [topic] if topic else []})
        if topic:
            update_topic_hub(vault, topic)
        vault.rebuild_index()
        vault.log("query", title, f"- question: {question}\n- consulted: " + ", ".join(f"[[{c}]]" for c in chosen))
        return title


# ── function API: each call builds the service and runs the method ──

def relevant_index(vault, *args, **kwargs):
    """index.md for a prompt. When the whole catalog is too long (hundreds of pages), keep the lines for (Same as Answerer(vault).relevant_index.)"""
    return Answerer(vault).relevant_index(*args, **kwargs)


def query(vault, *args, **kwargs):
    """Answer a question from the wiki. `context` = earlier turns of the same chat (follow-ups). (Same as Answerer(vault).query.)"""
    return Answerer(vault).query(*args, **kwargs)


def save_answer(vault, *args, **kwargs):
    """File an answer into the wiki as an analysis page. Returns its title. (Same as Answerer(vault).save_answer.)"""
    return Answerer(vault).save_answer(*args, **kwargs)
