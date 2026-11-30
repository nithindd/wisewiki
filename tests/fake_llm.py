"""A tiny fake LLM server for tests. Speaks three dialects on one port:
Ollama (/api/chat), OpenAI-compatible (/v1/chat/completions) and Anthropic (/v1/messages).
Every request is recorded in `server.calls` so tests can assert which provider was used."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def reply_for(prompt):
    if "TYPED relationships" in prompt:
        return json.dumps({"relations": [
            {"from": "Andrej Karpathy", "type": "defines", "to": "LLM Wiki", "reason": "He described it.", "confidence": "high"},
            {"from": "LLM Wiki", "type": "contradicts", "to": "Retrieval-Augmented Generation", "reason": "Compile once vs per question.", "confidence": "medium"},
            {"from": "LLM Wiki", "type": "extends", "to": "Retrieval-Augmented Generation", "reason": "Maybe builds on it.", "confidence": "low"},
            {"from": "LLM Wiki", "type": "loves", "to": "Andrej Karpathy", "confidence": "high"},
            {"from": "Ghost Page", "type": "uses", "to": "LLM Wiki", "confidence": "high"},
            {"from": "LLM Wiki", "type": "uses", "to": "LLM Wiki", "confidence": "high"},
        ]})
    if "Transcribe all text" in prompt:
        return "Scanned words: attention is all you need."
    if "Plan how to integrate" in prompt:
        if "Secret recipe" in prompt:
            return json.dumps({"source_title": "Family Recipes", "source_summary": "Private notes.",
                               "pages": [{"title": "Secret Sauce", "type": "concept", "summary": "A private recipe.", "reason": "x"}]})
        return json.dumps({
            "source_title": "The LLM Wiki Pattern",
            "source_summary": "How an LLM compiles sources into a persistent markdown wiki.",
            "pages": [
                {"title": "LLM Wiki", "type": "concept", "summary": "Pattern where an LLM maintains a wiki.", "reason": "core idea"},
                {"title": "Andrej Karpathy", "type": "entity", "summary": "Researcher who described the pattern.", "reason": "author"},
                {"title": "Retrieval-Augmented Generation", "type": "concept", "summary": "Retrieval at query time.", "reason": "contrast"},
            ],
        })
    if "You design a test of a claim" in prompt:
        claim = re.search(r"CLAIM: (.+)", prompt).group(1).strip()
        return json.dumps({"variables": ["dietary fiber", "gut microbiome diversity"],
                           "predictions": ["trials show more diversity with more fiber"],
                           "falsification": ["well-powered trials find no change"],
                           "angles": [{"angle": a, "queries": [f"{claim} {a}"]} for a in ("supporting", "opposing", "mechanistic", "meta", "adjacent")]})
    if "How does this source bear on the claim?" in prompt:
        src = prompt.split("SOURCE:", 1)[1].lower()
        stance = ("opposes" if "opposing" in src or "null" in src else "supports" if "supporting" in src or "mechanistic" in src
                  else "mixed" if "meta" in src else "irrelevant")
        return json.dumps({"stance": stance, "strength": "strong" if "opposing" in src or "null" in src else "moderate",
                           "kind": "trial", "finding": f"the source {stance} the claim"})
    if "You steer round" in prompt and "testing the claim" in prompt:
        claim = re.search(r"testing the claim: (.+)", prompt).group(1).strip()
        weaker = re.search(r"The (\w+) side has less evidence", prompt).group(1)
        rnd = int(re.search(r"round (\d+)", prompt).group(1))
        return json.dumps({"gaps": [f"too little {weaker} evidence"],
                           "queries": [{"angle": weaker, "query": f"{claim} {weaker} null results {rnd}"}], "done": False})
    if "Give a verdict on the claim" in prompt:
        return json.dumps({"verdict": "supported", "reasoning": "Several sources support it.", "for": ["trials"],
                           "against": ["null results"], "open_questions": ["long-term effects"]})
    if "You plan web research" in prompt:
        topic = re.search(r"TOPIC: (.+)", prompt).group(1).strip()
        names = re.findall(r"^- (\w+): ", prompt.split("ANGLES:")[1], re.M)
        return json.dumps({"angles": [{"angle": n, "queries": [f"{topic} {n}", f"{topic} {n} evidence"]} for n in names]
                                     + [{"angle": "made-up", "queries": ["ignored"]}]})
    if "You steer round" in prompt:
        rnd = int(re.search(r"round (\d+)", prompt).group(1))
        topic = re.search(r"research on: (.+)", prompt).group(1).strip()
        if rnd >= 3:                                   # round 3 repeats an old query: nothing new to search
            return json.dumps({"gaps": [], "queries": [{"angle": "academic", "query": f"{topic} academic"}], "done": False})
        return json.dumps({"gaps": [f"long-term effects (round {rnd})"],
                           "queries": [{"angle": "academic", "query": f"{topic} long term effects {rnd}"},
                                       {"angle": "contrarian", "query": f"{topic} criticism {rnd}"}], "done": False})
    if "Use ONLY the wiki pages below" in prompt:
        kind = re.search(r"Write a (.+?) about:", prompt).group(1)
        pages = re.findall(r"^=== \[\[(.+?)\]\] ===", prompt, re.M) or ["X"]
        p0, p1 = pages[0], pages[-1]
        if kind == "glossary":
            return (f"# Glossary\n\n- **Zeta term** — the last idea in the pages [[{p1}]]\n- **alpha term** — the first idea [[{p0}]]\n"
                    f"- **Uncited term** — no link here\n- **Alpha term** — a duplicate of alpha [[{p0}]]\n- **Beta** — middle idea [[{p1}]]")
        if kind == "comparison":
            items = re.search(r"ONE COLUMN PER ITEM: (.+?);", prompt).group(1).split(", ")
            return (f"# Comparison\n\n## At a glance\n\n| Dimension | {' | '.join(items)} |\n|---|" + "---|" * len(items) + "\n"
                    + f"| Purpose of each approach here | " + " | ".join(f"what {i} is for in practice [[{i}]]" for i in items) + " |\n\n"
                    + f"## Where they differ\n\n- {items[0]} keeps knowledge compiled while {items[1]} retrieves it fresh [[{items[0]}]]\n")
        if kind == "study guide":
            qs = "\n".join(f"{i}. What does page {i} explain about the subject?\n   - Answer: it explains a key idea [[{p0}]]" for i in range(1, 7))
            return f"# Guide\n\n## Key ideas\n\n- {p0} is a key idea that the pages describe [[{p0}]]\n\n## Check yourself\n\n{qs}"
        if kind == "slide deck":
            bullets = "\n".join(f"- point number {i} drawn from the wiki pages [[{p0}]]" for i in range(1, 9))
            return f"# Deck\nA subtitle\n\n---\n\n## Overview\n\n{bullets}\n\n---\n\n## Detail\n\n- one more point from the pages [[{p1}]]"
        return (f"# Report\n\n## Summary\n\n{p0} is central to the subject, according to the pages [[{p0}]].\n\n"
                f"An uncited paragraph that states a fact without any link at all here.\n\n## Themes\n\n"
                f"- {p1} matters for the subject because the pages say so [[{p1}]]\n"
                f"- A claim citing an unknown page that does not exist anywhere [[Ghost Page]]\n\n"
                f"## Gaps and open questions\n\n- nothing about long-term effects in these pages at all")
    if "Which wiki pages" in prompt:
        return json.dumps({"pages": ["LLM Wiki", "Retrieval-Augmented Generation", "Secret Sauce"], "answer_title": "LLM Wiki vs RAG"})
    if "Answer the question" in prompt:
        return "The [[LLM Wiki]] compiles knowledge once; [[Retrieval-Augmented Generation]] re-derives it per question."
    if "health-checking" in prompt:
        return "## Possible contradictions\n- none"
    m = re.search(r'PAGE: "([^"]+)"', prompt)
    title = m.group(1) if m else "Page"
    # wrapped in a fence + junk frontmatter on purpose: the engine must clean it up
    s = re.search(r"NEW SOURCE — cite it as \[\[([^\]]+)\]\]", prompt)
    cite = (f"\n\nThe source describes {title} as a durable, compounding way to keep what you learn in one place.[^src]"
            f"\n\n## Timeline\n\n- April 4, 2023: {title} is described in the source[^src]\n- 2023-02-30: an impossible date[^src]"
            f"\n- 2021: an earlier milestone for {title}"
            f"\n\n[^src]: [[{s.group(1)}]]") if s else ""
    return f"```markdown\n---\ntitle: junk\n---\n# {title}\n\n{title} relates to [[LLM Wiki]] and [[Not Yet Written]].{cite}\n```"


SYNONYMS = {"automobile": "car", "automobiles": "car", "vehicle": "car", "cars": "car", "maintenance": "care", "servicing": "care",
            "physician": "doctor", "doctors": "doctor"}


def fake_embedding(text, dim=64):
    """Deterministic toy embedding: hashed bag of words with a few synonyms folded together, so tests can show
    a question finding a page that shares no keywords with it."""
    import hashlib
    import math
    v = [0.0] * dim
    for w in re.findall(r"[a-z]+", text.lower()):
        if len(w) < 3 or w in ("the", "and", "how", "for", "you", "your", "about", "what"):
            continue
        w = SYNONYMS.get(w, w)
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % dim] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _images_in(obj):
    """Decoded bytes of every base64 image in a chat request (Ollama 'images', OpenAI data URIs, Anthropic 'data')."""
    import base64
    out = []
    if isinstance(obj, dict):
        for v in obj.values():
            out += _images_in(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _images_in(v)
    elif isinstance(obj, str) and len(obj) > 80:
        s = obj.split(",", 1)[1] if obj.startswith("data:") else obj
        try:
            out.append(base64.b64decode(s, validate=True))
        except Exception:
            pass
    return out


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html, code=200):
        body = html.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _xml(self, s):
        body = s.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _results(self):
        """The same five search results for every search engine: two good pages, a thin one, a 404 and a blocked domain."""
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        return [("Graph RAG explained", f"{base}/page/graph-rag", "How graph-aware retrieval works."),
                ("Thin page", f"{base}/page/thin", "Almost nothing here."),
                ("Gone page", f"{base}/page/missing", "This one 404s."),
                ("Spam farm", "http://blocked.example/spam", "Blocked by the block list."),
                ("Knowledge graphs for LLMs", f"{base}/page/kg-llm", "Knowledge graphs meet language models.")]

    def do_GET(self):  # /api/tags or /v1/models, plus search engines and pages for research tests
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/search", "/res/v1/web/search"):
            import time
            time.sleep(getattr(self.server, "delay", 0))
            self.server.calls.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": {}})
            if u.path == "/search":                                  # SearXNG
                if q.get("format") != ["json"]:
                    return self._html("<html>no</html>", 403)
                if "microbiome" in q["q"][0]:                         # deep-research tests: results depend on the query
                    base = f"http://127.0.0.1:{self.server.server_address[1]}"
                    slug = re.sub(r"[^a-z0-9]+", "-", q["q"][0].lower()).strip("-")
                    res = [{"title": f"{q['q'][0]} part {i}", "url": f"{base}/page/q-{slug}-{i}", "content": f"About the gut microbiome: {q['q'][0]}"}
                           for i in (1, 2)]
                    res.append({"title": "Cheap watches", "url": f"{base}/page/spam-{slug}", "content": "Buy cheap watches online today"})
                    return self._send({"query": q["q"][0], "results": res})
                return self._send({"query": q["q"][0], "results": [{"title": t, "url": l, "content": s} for t, l, s in self._results()]})
            if self.headers.get("X-Subscription-Token") != "brave-test-key":   # Brave
                return self._send({"error": "bad key"}, 401)
            n = int(q.get("count", ["20"])[0])
            return self._send({"web": {"results": [{"title": t, "url": l, "description": s} for t, l, s in self._results()[:n]]}})
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        if u.path == "/sitemap.xml":
            return self._xml(f'<?xml version="1.0"?><sitemapindex><sitemap><loc>{base}/sitemap-posts.xml</loc></sitemap>'
                             f'<sitemap><loc>{base}/sitemap-pages.xml</loc></sitemap></sitemapindex>')
        if u.path == "/sitemap-posts.xml":
            return self._xml("<urlset>" + "".join(f"<url><loc>{base}/page/post-{x}</loc></url>" for x in ("alpha", "beta")) +
                             f"<url><loc>{base}/page/thin</loc></url></urlset>")
        if u.path == "/sitemap-pages.xml":
            return self._xml(f"<urlset><url><loc>{base}/page/about-us</loc></url></urlset>")
        if u.path == "/cdx/search/cdx":
            rows = [["timestamp", "original", "statuscode", "digest"]] + [[ts, q["url"][0], "200", f"D{ts}"] for ts in
                                                                            ("20190101000000", "20200601000000", "20220101000000", "20240301000000")]
            return self._send(rows)
        if u.path.startswith("/web/"):
            ts = u.path.split("/")[2][:4]
            body = f"<p>The history page as archived in {ts}: the project changed a lot that year and wrote about it at length.</p>" * 12
            return self._html(f"<html><head><title>History {ts}</title></head><body><article><h1>History {ts}</h1>{body}</article></body></html>")
        if u.path == "/page/changing":
            v_ = getattr(self.server, "version", 1)
            body = f"<p>Version {v_} of a page that changes over time, with enough words to count as a real page.</p>" * 12
            return self._html(f"<html><head><title>Changing page</title></head><body><article><h1>Changing page</h1>{body}</article></body></html>")
        if u.path.startswith("/page/"):
            name = u.path.split("/")[-1]
            if name == "missing":
                return self._html("<html><body>Not found</body></html>", 404)
            if name == "thin":
                return self._html("<html><head><title>Thin page</title></head><body><p>Too short.</p></body></html>")
            title = {"graph-rag": "Graph RAG explained", "kg-llm": "Knowledge graphs for LLMs"}.get(name, name)
            para = (f"<p>{title}: retrieval that follows typed links between notes finds evidence that keyword search "
                    "misses, because related pages are pulled in through their relationships rather than shared words.</p>")
            return self._html(f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1>{para * 12}</article></body></html>")
        self._send({"models": [{"name": "fake:latest"}], "data": [{"id": "fake"}]})

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": req})
        if self.path == "/tavily/search":                    # Tavily
            if self.headers.get("Authorization") != "Bearer tvly-test":
                return self._send({"detail": {"error": "Unauthorized"}}, 401)
            return self._send({"query": req["query"], "results": [{"title": t, "url": l, "content": s, "score": 0.9 - i / 10}
                                                                  for i, (t, l, s) in enumerate(self._results()[:req.get("max_results", 5)])]})
        if self.path.endswith("/api/embed"):                 # Ollama embeddings
            inp = req["input"] if isinstance(req["input"], list) else [req["input"]]
            return self._send({"embeddings": [fake_embedding(x) for x in inp], "prompt_eval_count": 7 * len(inp)})
        if self.path.endswith("/embeddings"):                # OpenAI-compatible embeddings
            inp = req["input"] if isinstance(req["input"], list) else [req["input"]]
            return self._send({"data": [{"index": i, "embedding": fake_embedding(x)} for i, x in enumerate(inp)],
                               "usage": {"prompt_tokens": 7 * len(inp), "total_tokens": 7 * len(inp)}})
        prompt = req["messages"][-1]["content"]
        if isinstance(prompt, list):     # multimodal content (OpenAI / Anthropic): keep the text parts
            prompt = " ".join(x.get("text", "") for x in prompt if isinstance(x, dict))
        out = reply_for(prompt)
        if "Describe this image for a knowledge base" in prompt:
            imgs = _images_in(req)
            out = "DECORATIVE" if any(b"DECORATIVE" in x for x in imgs) else \
                "A bar chart titled Revenue by year: revenue rises from 2 million in 2020 to 9 million in 2024."
        if self.path.endswith("/v1/messages"):
            if "temperature" in req:
                return self._send({"type": "error", "error": {"message": "temperature: removed"}}, 400)
            return self._send({"content": [{"type": "text", "text": out}], "stop_reason": "end_turn",
                               "usage": {"input_tokens": 100, "output_tokens": 20}})
        if self.path.endswith("/chat/completions"):
            if str(req.get("model", "")).startswith("grok"):
                # xAI style: reasoning counted on top of completion_tokens, exact cost in USD ticks (1e-10 $)
                usage = {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 90,
                         "completion_tokens_details": {"reasoning_tokens": 30}, "cost_in_usd_ticks": 12_345_678}
            else:
                # OpenAI style: reasoning already inside completion_tokens; some prompt tokens cached
                usage = {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60,
                         "completion_tokens_details": {"reasoning_tokens": 4}, "prompt_tokens_details": {"cached_tokens": 20}}
            return self._send({"choices": [{"message": {"role": "assistant", "content": out}}], "usage": usage})
        self._send({"message": {"role": "assistant", "content": out}, "prompt_eval_count": 10, "eval_count": 5})


def start():
    """Start the fake server on a free port; returns (server, base_url). server.calls records requests."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.calls = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"
