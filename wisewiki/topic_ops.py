"""wisewiki.topic_ops: Topics: members, hub pages, rename, move, delete and the trash."""

import datetime as dt
import json
import re
import shutil
from pathlib import Path

from .util import _slug, clean_title, dump_frontmatter, parse_frontmatter, stamp
from .quality import drop_citations
from .timeline import all_events, timeline_lines
from .util import VaultService


# ───────────────────────────── topic management & trash ─────────────────────────────

def _topics_of(meta):
    t = meta.get("topics") or []
    return [t] if isinstance(t, str) else list(t)


def _rewrite(path, fn):
    meta, body = parse_frontmatter(Path(path).read_text("utf8", errors="replace"))
    meta, body = fn(meta, body)
    Path(path).write_text(dump_frontmatter(meta) + "\n" + body.strip() + "\n", "utf8")


def move_topic(src, topic, dest, copy=False, reingest=False, log=print, llm=None):
    """Move (or copy) a topic into another notebook.
    reingest=False: copy its raw files and pages as they are (fast, no LLM).
    reingest=True : copy only its raw files and compile them again in the destination, so the new
                    notebook's pages contain only that domain (uses the LLM)."""
    from .ingestion import ingest   # local import avoids a circular import
    if src.root == dest.root:
        raise ValueError("source and destination notebook are the same")
    members, hub = topic_members(src, topic)
    if not members:
        raise ValueError(f"no pages tagged '{topic}'")
    name = hub["meta"].get("topic") if hub else topic
    raws = [str(pg["meta"]["raw"]) for pg in members if pg["meta"].get("type") == "source" and pg["meta"].get("raw")
            and (src.root / pg["meta"]["raw"]).exists()]
    for rel in raws:
        (dest.root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src.root / rel, dest.root / rel)
    copied = 0
    if reingest:
        for rel in raws:
            ingest(dest, dest.root / rel, log, topic=name, llm=llm)
    else:
        for pg in members + ([hub] if hub else []):
            rel = pg["path"].relative_to(src.root)
            target = dest.root / rel
            if target.exists():
                log(f"  skipped [[{pg['title']}]] — already in the destination")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pg["path"], target)
            copied += 1
        # keep the destination clean: only this topic's tag, and no links to sources that stayed behind
        here = {p.stem for p in dest.wiki.rglob("*.md")}
        n = str(name).lower()
        def tidy(meta, body):
            if meta.get("type") == "topic":
                return meta, body
            left = [x for x in (meta.get("sources") or []) if x not in here]
            meta = {**meta, "topics": [x for x in _topics_of(meta) if str(x).lower() == n] or [name],
                    "sources": [x for x in (meta.get("sources") or []) if x in here]}
            for x in left:
                body = re.sub(rf"(?m)^\s*[-*]\s*\[\[{re.escape(x)}(\|[^\]]*)?\]\]\s*$\n?", "", body)
            return meta, body
        for pg in members:
            target = dest.root / pg["path"].relative_to(src.root)
            if target.exists():
                _rewrite(target, tidy)
        update_topic_hub(dest, name)
        dest.rebuild_index()
        dest.log("topic", f"received {name}", f"- from {src.root.name}: {copied} pages, {len(raws)} raw files")
    result = {"topic": name, "raws": len(raws), "pages": copied, "reingested": bool(reingest)}
    if not copy:
        result["removed"] = delete_topic(src, name, log)
    log(f"✓ {'copied' if copy else 'moved'} topic '{name}' → {dest.root.name}: {len(raws)} sources"
        + (", re-compiled there" if reingest else f", {copied} pages"))
    return result


class TopicManager(VaultService):
    """Topics: members, hub pages, rename, move, delete and the trash.

    Get one with vault.topic_manager; the module-level functions below do the same for code written before the package."""

    def topic_members(self, topic):
        """(pages tagged with the topic, its hub page or None)."""
        vault = self.vault
        t = str(topic).lower()
        members, hub = [], None
        for pg in vault.page_meta_all():
            if pg["meta"].get("type") == "topic" and str(pg["meta"].get("topic", "")).lower() == t:
                hub = pg
            elif t in [str(x).lower() for x in _topics_of(pg["meta"])]:
                members.append(pg)
        return members, hub

    def plan_topic_delete(self, topic):
        """What 'delete topic and its content' would do — nothing is changed."""
        vault = self.vault
        t = str(topic).lower()
        members, hub = self.topic_members(topic)
        if not members and not hub:
            raise ValueError(f"no topic '{topic}'")
        only_here = lambda pg: all(str(x).lower() == t for x in _topics_of(pg["meta"]))
        del_sources = [pg for pg in members if pg["meta"].get("type") == "source" and only_here(pg)]
        gone = {pg["title"] for pg in del_sources}
        delete, keep = list(del_sources), []
        for pg in members:
            if pg in del_sources:
                continue
            typ = pg["meta"].get("type")
            srcs = set(pg["meta"].get("sources") or [])
            if only_here(pg) and (typ == "analysis" or (typ in ("entity", "concept") and srcs <= gone)):
                delete.append(pg)        # exists only because of this topic
            else:
                keep.append(pg)          # shared with other topics/sources: keep, just untag
        raws = []
        for pg in del_sources:
            r = pg["meta"].get("raw")
            if r and (vault.root / r).exists():
                raws.append(str(r))
        deleted_titles = {pg["title"] for pg in delete}
        member_titles = {pg["title"] for pg in members}
        cleaned = [pg["title"] for pg in vault.page_meta_all()
                   if pg["title"] not in member_titles and pg["title"] not in deleted_titles
                   and set(pg["meta"].get("sources") or []) & gone]
        return {"topic": hub["meta"].get("topic") if hub else topic, "hub": hub["title"] if hub else None,
                "delete": sorted(deleted_titles), "keep": sorted(pg["title"] for pg in keep),
                "raws": raws, "cleaned": sorted(cleaned), "sources_deleted": sorted(gone)}

    def to_trash(self, label, rel_paths, backup=()):
        """Move files into vault/.trash/<id>/ keeping their paths, so they can be restored.
        `backup` = files about to be edited: their current version is saved so a restore undoes the edit too."""
        vault = self.vault
        tid = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{_slug(label, 40)}"
        box = vault.root / ".trash" / tid
        moved, saved = [], []
        for rel in backup:
            srcf = vault.root / rel
            if srcf.exists():
                dest = box / "_edited" / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(srcf, dest)
                saved.append(Path(rel).as_posix())
        for rel in rel_paths:
            src = vault.root / rel
            if not src.exists():
                continue
            dest = box / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
            moved.append(Path(rel).as_posix())
        box.mkdir(parents=True, exist_ok=True)
        (box / "manifest.json").write_text(json.dumps({"id": tid, "label": label, "ts": stamp(), "files": moved, "edited": saved}, indent=2), "utf8")
        return tid

    def list_trash(self):
        vault = self.vault
        out = []
        for m in sorted((vault.root / ".trash").glob("*/manifest.json"), reverse=True):
            try:
                out.append(json.loads(m.read_text("utf8")))
            except ValueError:
                pass
        return out

    def restore_trash(self, tid):
        vault = self.vault
        box = vault.root / ".trash" / Path(tid).name
        man = json.loads((box / "manifest.json").read_text("utf8"))
        restored, skipped = [], []
        for rel in man["files"]:
            src, dest = box / rel, vault.root / rel
            if dest.exists():
                skipped.append(rel)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
            restored.append(rel)
        for rel in man.get("edited", []):          # put back the pre-change version of edited pages
            src = box / "_edited" / rel
            if src.exists():
                (vault.root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, vault.root / rel)
                restored.append(rel)
        if not skipped:
            shutil.rmtree(box, ignore_errors=True)
        vault.rebuild_index()
        vault.log("restore", man["label"], f"- restored {len(restored)} files" + (f"; skipped {len(skipped)} (already exist)" if skipped else ""))
        return {"restored": restored, "skipped": skipped}

    def empty_trash(self, tid=None):
        vault = self.vault
        base = vault.root / ".trash"
        targets = [base / Path(tid).name] if tid else list(base.glob("*"))
        for t in targets:
            shutil.rmtree(t, ignore_errors=True)
        return len(targets)

    def untag_topic(self, topic, log=print):
        vault = self.vault
        members, hub = self.topic_members(topic)
        if not members and not hub:
            raise ValueError(f"no topic '{topic}'")
        t = str(topic).lower()
        tid = self.to_trash(f"topic {topic} (untag)", [hub["path"].relative_to(vault.root).as_posix()] if hub else [],
                       backup=[pg["path"].relative_to(vault.root).as_posix() for pg in members])
        for pg in members:
            _rewrite(pg["path"], lambda m, b: ({**m, "topics": [x for x in _topics_of(m) if str(x).lower() != t]}, b))
        vault.rebuild_index()
        vault.log("topic", f"untagged {topic}", f"- {len(members)} pages untagged; hub page moved to trash" + (f" ({tid})" if tid else ""))
        log(f"✓ removed topic '{topic}' from {len(members)} pages" + (f"; hub page in trash {tid}" if tid else ""))
        return {"untagged": len(members), "trash": tid}

    def delete_topic(self, topic, log=print):
        vault = self.vault
        plan = self.plan_topic_delete(topic)
        t = str(topic).lower()
        gone = set(plan["sources_deleted"])
        pages = {pg["title"]: pg for pg in vault.page_meta_all()}
        rels = [pages[x]["path"].relative_to(vault.root).as_posix() for x in plan["delete"]] + plan["raws"]
        if plan["hub"]:
            rels.append(pages[plan["hub"]]["path"].relative_to(vault.root).as_posix())
        edited = [pages[x]["path"].relative_to(vault.root).as_posix() for x in plan["keep"] + plan["cleaned"] if x in pages]
        tid = self.to_trash(f"topic {plan['topic']}", rels, backup=edited)

        def clean(meta, body):
            meta = {**meta, "topics": [x for x in _topics_of(meta) if str(x).lower() != t],
                    "sources": [s for s in (meta.get("sources") or []) if s not in gone]}
            for s in gone:   # drop "- [[Deleted Source]]" lines from Sources / Related sections
                body = re.sub(rf"(?m)^\s*[-*]\s*\[\[{re.escape(s)}(\|[^\]]*)?\]\]\s*$\n?", "", body)
            return meta, drop_citations(body, gone)
        for title in plan["keep"] + plan["cleaned"]:
            if title in pages and pages[title]["path"].exists():
                _rewrite(pages[title]["path"], clean)
        vault.rebuild_index()
        vault.log("topic", f"deleted {plan['topic']}",
                  f"- moved to trash ({tid}): {len(plan['delete'])} pages, {len(plan['raws'])} raw files\n"
                  f"- untagged/cleaned: {len(plan['keep']) + len(plan['cleaned'])} pages")
        log(f"✓ deleted topic '{plan['topic']}': {len(plan['delete'])} pages and {len(plan['raws'])} sources moved to trash "
            f"({tid}); {len(plan['keep'])} shared pages kept. Restore with: wisewiki.py trash restore {tid}")
        return {**plan, "trash": tid}

    def rename_topic(self, old, new, log=print):
        vault = self.vault
        new = clean_title(new)
        members, hub = self.topic_members(old)
        if not members and not hub:
            raise ValueError(f"no topic '{old}'")
        o = str(old).lower()
        def swap(meta, body):
            tops = []
            for x in _topics_of(meta):
                x = new if str(x).lower() == o else x
                if x.lower() not in [y.lower() for y in tops]:
                    tops.append(x)
            return {**meta, "topics": tops}, body
        for pg in members:
            _rewrite(pg["path"], swap)
        _, existing = self.topic_members(new)
        if hub and existing and existing["path"] != hub["path"]:
            self.to_trash(f"topic {old} hub (merged)", [hub["path"].relative_to(vault.root).as_posix()])   # merge into existing hub
        elif hub:
            title = new if not vault.find(new) or vault.find(new) == hub["path"] else clean_title(f"{new} (topic)")
            _rewrite(hub["path"], lambda m, b: ({**m, "topic": new, "title": title}, re.sub(r"^# .*$", f"# {title}", b, count=1, flags=re.M)))
            if hub["path"].stem != title:
                hub["path"].rename(hub["path"].with_name(f"{title}.md"))
        self.update_topic_hub(new)
        vault.rebuild_index()
        vault.log("topic", f"renamed {old} → {new}", f"- {len(members)} pages")
        log(f"✓ topic '{old}' → '{new}' ({len(members)} pages)" + (" — merged into the existing topic" if existing else ""))
        return {"renamed": len(members), "merged": bool(existing)}

    def topics(self):
        """topic name -> number of pages tagged with it."""
        vault = self.vault
        out = {}
        for pg in vault.page_meta_all():
            for t in (pg["meta"].get("topics") or []):
                out[t] = out.get(t, 0) + 1
            if pg["meta"].get("type") == "topic" and pg["meta"].get("topic"):
                out.setdefault(pg["meta"]["topic"], 0)
        return dict(sorted(out.items(), key=lambda kv: kv[0].lower()))

    def update_topic_hub(self, topic):
        """(Re)build the hub page for a topic: links to every source and page filed under it."""
        vault = self.vault
        topic = clean_title(topic)
        allp = vault.page_meta_all()
        hub = next((pg for pg in allp if pg["meta"].get("type") == "topic" and str(pg["meta"].get("topic", "")).lower() == topic.lower()), None)
        if hub:
            title, path, body = hub["title"], hub["path"], hub["body"]
        else:
            title = topic if not vault.find(topic) else clean_title(f"{topic} (topic)")
            path, body = None, ""
        members = [pg for pg in allp if pg["title"] != title and topic.lower() in [str(t).lower() for t in (pg["meta"].get("topics") or [])]]
        start, end = "<!-- wisewiki:topic-start -->", "<!-- wisewiki:topic-end -->"
        intro = body.split(start)[0].strip() if start in body else (
            f"# {title}\n\nHub for the topic **{topic}**: every source and page filed under it. "
            "Write your own notes above the line below; the list underneath is regenerated by wisewiki on every ingest.")
        names = [("source", "Sources"), ("entity", "Entities"), ("concept", "Concepts"), ("analysis", "Questions & analyses"),
                 ("output", "Outputs")]
        lines = [start]
        for key, label in names:
            items = sorted((pg for pg in members if pg["meta"].get("type") == key), key=lambda x: x["title"].lower())
            if not items:
                continue
            lines += ["", f"## {label} ({len(items)})"]
            for pg in items:
                summ = str(pg["meta"].get("summary") or "").strip()
                url = pg["meta"].get("url")
                lines.append(f"- [[{pg['title']}]]" + (f" — {summ}" if summ else "") + (f" ([web]({url}))" if url else ""))
        events = all_events(vault, pages=members)
        if events:
            lines += ["", f"## Timeline ({len(events)})"] + [l.replace("## ", "### ", 1) if l.startswith("## ") else l
                                                             for l in timeline_lines(events)[1:]]
        lines += ["", end]
        vault.write_page(title, "topic", intro + "\n\n---\n" + "\n".join(lines),
                         {"topic": topic, "summary": f"Topic hub: {len(members)} pages on {topic}"}, path=path)
        return title


# ── function API: each call builds the service and runs the method ──

def topic_members(vault, *args, **kwargs):
    """(pages tagged with the topic, its hub page or None). (Same as TopicManager(vault).topic_members.)"""
    return TopicManager(vault).topic_members(*args, **kwargs)


def plan_topic_delete(vault, *args, **kwargs):
    """What 'delete topic and its content' would do — nothing is changed. (Same as TopicManager(vault).plan_topic_delete.)"""
    return TopicManager(vault).plan_topic_delete(*args, **kwargs)


def to_trash(vault, *args, **kwargs):
    """Move files into vault/.trash/<id>/ keeping their paths, so they can be restored. (Same as TopicManager(vault).to_trash.)"""
    return TopicManager(vault).to_trash(*args, **kwargs)


def list_trash(vault, *args, **kwargs):
    """See TopicManager.list_trash. (Same as TopicManager(vault).list_trash.)"""
    return TopicManager(vault).list_trash(*args, **kwargs)


def restore_trash(vault, *args, **kwargs):
    """See TopicManager.restore_trash. (Same as TopicManager(vault).restore_trash.)"""
    return TopicManager(vault).restore_trash(*args, **kwargs)


def empty_trash(vault, *args, **kwargs):
    """See TopicManager.empty_trash. (Same as TopicManager(vault).empty_trash.)"""
    return TopicManager(vault).empty_trash(*args, **kwargs)


def untag_topic(vault, *args, **kwargs):
    """See TopicManager.untag_topic. (Same as TopicManager(vault).untag_topic.)"""
    return TopicManager(vault).untag_topic(*args, **kwargs)


def delete_topic(vault, *args, **kwargs):
    """See TopicManager.delete_topic. (Same as TopicManager(vault).delete_topic.)"""
    return TopicManager(vault).delete_topic(*args, **kwargs)


def rename_topic(vault, *args, **kwargs):
    """See TopicManager.rename_topic. (Same as TopicManager(vault).rename_topic.)"""
    return TopicManager(vault).rename_topic(*args, **kwargs)


def topics(vault, *args, **kwargs):
    """topic name -> number of pages tagged with it. (Same as TopicManager(vault).topics.)"""
    return TopicManager(vault).topics(*args, **kwargs)


def update_topic_hub(vault, *args, **kwargs):
    """(Re)build the hub page for a topic: links to every source and page filed under it. (Same as TopicManager(vault).update_topic_hub.)"""
    return TopicManager(vault).update_topic_hub(*args, **kwargs)
