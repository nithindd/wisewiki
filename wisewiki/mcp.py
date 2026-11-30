"""wisewiki.mcp: Read-only MCP server so other AI tools can use the wiki."""

import json
import sys

from .config import APP_VERSION, MCP_VERSIONS, SPECIAL
from .util import clean_title
from .llm import LLMError
from .privacy import private_titles
from .relations import page_relations
from .search import keyword_hits
from .quality import contradicted_titles, page_confidence
from .timeline import all_events
from .topic_ops import topics
from .answering import query


class MCPWiki:
    def __init__(self, vault, allow_ask=False, include_private=False, all_notebooks=False):
        self.vault, self.allow_ask, self.include_private = vault, allow_ask, include_private
        self.lib = vault.library if all_notebooks else None

    def _v(self, nb=None):
        if not nb or not self.lib:
            return self.vault
        slug = self.lib.resolve(nb)
        if self.lib.data()["notebooks"][slug].get("archived"):
            raise ValueError(f"the notebook {nb} is archived")
        return self.lib.vault(slug)

    def _hidden(self, v):
        return set() if self.include_private else set(private_titles(v, v.config()))

    def tools(self):
        nbp = {"notebook": {"type": "string", "description": "notebook name (default: " +
                            ("the active one" if self.lib else "this server's notebook") + ")"}} if self.lib else {}
        ro = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
        out = [
            {"name": "search_wiki", "title": "Search the wiki",
             "description": "Find the wiki pages most relevant to a query (keyword + meaning search, then pages they link to). "
                            "Returns titles, summaries, page type and confidence. Read a page with read_page.",
             "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "n": {"type": "integer", "minimum": 1, "maximum": 30},
                                                               "topic": {"type": "string"}, **nbp}, "required": ["query"]}, "annotations": ro},
            {"name": "read_page", "title": "Read a wiki page",
             "description": "The full markdown of one wiki page, with its type, sources, confidence and links. Wikilinks look like [[Page Title]].",
             "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}, **nbp}, "required": ["title"]}, "annotations": ro},
            {"name": "list_pages", "title": "List wiki pages",
             "description": "Page titles with one-line summaries, optionally filtered by topic or type (source, entity, concept, analysis, output).",
             "inputSchema": {"type": "object", "properties": {"topic": {"type": "string"}, "type": {"type": "string"},
                                                               "limit": {"type": "integer", "minimum": 1, "maximum": 1000}, **nbp}}, "annotations": ro},
            {"name": "list_topics", "title": "List topics", "description": "The wiki's topics and how many pages each has.",
             "inputSchema": {"type": "object", "properties": {**nbp}}, "annotations": ro},
            {"name": "get_timeline", "title": "Dated events", "description": "Dated events from the pages' Timeline sections, oldest first.",
             "inputSchema": {"type": "object", "properties": {"topic": {"type": "string"}, **nbp}}, "annotations": ro},
        ]
        if self.lib:
            out.append({"name": "list_notebooks", "title": "List notebooks", "description": "The notebooks this wiki has (each is a separate wiki).",
                        "inputSchema": {"type": "object", "properties": {}}, "annotations": ro})
        if self.allow_ask:
            out.append({"name": "ask_wiki", "title": "Ask the wiki",
                        "description": "Answer a question from the wiki's pages with the wiki's own model, citing [[pages]]. Slower than search_wiki + read_page.",
                        "inputSchema": {"type": "object", "properties": {"question": {"type": "string"}, **nbp}, "required": ["question"]},
                        "annotations": {**ro, "openWorldHint": True}})
        return out

    def call(self, name, a):
        v = self._v(a.get("notebook"))
        hidden = self._hidden(v)
        meta_of = {pg["title"]: pg["meta"] for pg in v.page_meta_all()}
        if name == "search_wiki":
            why = {}
            hits = [h for h in keyword_hits(v, str(a.get("query") or ""), n=int(a.get("n") or 8), topic=a.get("topic") or None, explain=why)
                    if h not in hidden]
            contra = contradicted_titles(v.page_meta_all())
            rows = []
            for h in hits:
                m = meta_of.get(h, {})
                pth = v.find(h)
                conf = page_confidence(m, v.read_page(pth)[1], h.lower() in contra, int(v.config().get("stale_days") or 0))[0] if pth else None
                rows.append({"title": h, "type": m.get("type", ""), "summary": m.get("summary", ""), "topics": m.get("topics") or [],
                             **({"confidence": conf} if conf else {}), **({"found_via": why[h]} if h in why else {})})
            return json.dumps({"results": rows}, ensure_ascii=False, indent=1)
        if name == "read_page":
            p_ = v.find(clean_title(a.get("title") or ""))
            if not p_ or p_.stem in hidden:
                raise ValueError(f"no page “{a.get('title')}”" + (" (or it is private)" if p_ else ""))
            m, body = v.read_page(p_)
            head = {k: m[k] for k in ("type", "summary", "topics", "sources", "updated", "url", "verdict") if m.get(k)}
            rels = page_relations(m)
            return (f"# {p_.stem}\n\n" + "".join(f"- {k}: {', '.join(map(str, val)) if isinstance(val, list) else val}\n" for k, val in head.items()) +
                    ("".join(f"- {r['type']} → [[{r['to']}]]\n" for r in rels)) + "\n---\n\n" + body.strip())
        if name == "list_pages":
            tp, ty, lim = (a.get("topic") or "").lower(), (a.get("type") or "").lower(), int(a.get("limit") or 300)
            rows = [{"title": t_, "type": m.get("type", ""), "summary": m.get("summary", "")} for t_, m in sorted(meta_of.items())
                    if t_.lower() not in SPECIAL and t_ not in hidden and (not ty or m.get("type") == ty)
                    and (not tp or tp in [str(x).lower() for x in (m.get("topics") or [])])]
            return json.dumps({"pages": rows[:lim], "total": len(rows)}, ensure_ascii=False, indent=1)
        if name == "list_topics":
            priv = {str(x).lower() for x in (v.config().get("private_topics") or [])} if not self.include_private else set()
            return json.dumps({k: n for k, n in topics(v).items() if k.lower() not in priv}, ensure_ascii=False, indent=1)
        if name == "get_timeline":
            evs = [e for e in all_events(v, a.get("topic") or None) if not set(e["pages"]) & hidden]
            return json.dumps({"events": [{k: e[k] for k in ("date", "what", "pages", "sources")} for e in evs]}, ensure_ascii=False, indent=1)
        if name == "list_notebooks" and self.lib:
            return json.dumps([{"name": n["name"], "description": n["description"], "pages": n["pages"]}
                               for n in self.lib.listing() if not n["archived"]], ensure_ascii=False, indent=1)
        if name == "ask_wiki" and self.allow_ask:
            r = query(v, str(a.get("question") or ""), log=lambda *x: None, record=False)
            return r["answer"] + "\n\n---\nPages read: " + ", ".join(f"[[{x}]]" for x in r["pages"])
        raise ValueError(f"unknown tool {name}")

    def handle(self, msg):
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:                                    # a notification (e.g. notifications/initialized)
            return None
        try:
            if method == "initialize":
                want = params.get("protocolVersion")
                res = {"protocolVersion": want if want in MCP_VERSIONS else MCP_VERSIONS[0],
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "wisewiki", "title": "WiseWiki", "version": APP_VERSION},
                       "instructions": "A personal knowledge base compiled by an LLM. Use search_wiki to find pages, then read_page to read them; "
                                       "cite pages by their [[Title]]. Read-only."}
            elif method == "ping":
                res = {}
            elif method == "tools/list":
                res = {"tools": self.tools()}
            elif method == "tools/call":
                try:
                    text = self.call(params.get("name"), params.get("arguments") or {})
                    res = {"content": [{"type": "text", "text": text}], "isError": False}
                except (ValueError, LLMError, SystemExit) as e:
                    res = {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
            elif method in ("resources/list", "prompts/list"):
                res = {method.split("/")[0]: []}
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
            return {"jsonrpc": "2.0", "id": mid, "result": res}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}


def mcp_serve(vault, allow_ask=False, include_private=False, all_notebooks=False, stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    srv = MCPWiki(vault, allow_ask, include_private, all_notebooks)
    print(f"WiseWiki MCP server: {vault.root} (read-only" + (", ask_wiki on" if allow_ask else "") +
          (", private pages included" if include_private else "") + ")", file=sys.stderr)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            out = [r for r in (srv.handle(m) for m in msg) if r] if isinstance(msg, list) else srv.handle(msg)
        if out:
            stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            stdout.flush()
