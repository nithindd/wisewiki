"""Smoke and unit tests. Run with:  python -m unittest discover -s tests -v"""
import json
import os
import sys
import shutil
import tempfile
import subprocess
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wisewiki as L  # noqa: E402
import fake_llm  # noqa: E402

SCRIPT = Path(L.__file__).resolve().parent.parent / "wisewiki.py"   # the launcher


def quiet(*_a, **_k):
    pass


class Helpers(unittest.TestCase):
    def test_frontmatter_roundtrip(self):
        meta = {"title": "A: B", "type": "concept", "sources": ["X", "Y"], "summary": 'say "hi"'}
        text = L.dump_frontmatter(meta) + "\nbody"
        back, body = L.parse_frontmatter(text)
        self.assertEqual(back["title"], "A: B")
        self.assertEqual(back["sources"], ["X", "Y"])
        self.assertEqual(back["summary"], 'say "hi"')
        self.assertEqual(body.strip(), "body")

    def test_clean_title(self):
        self.assertEqual(L.clean_title("a/b: c#d [e]"), "a b c d e")
        self.assertEqual(L.clean_title(""), "Untitled")

    def test_links(self):
        self.assertEqual(L.links_in("see [[A]], [[B|alias]] and [[C#h]]"), ["A", "B", "C"])

    def test_clean_body_strips_fences_and_frontmatter(self):
        out = L.clean_body("```markdown\n---\nx: 1\n---\n# Wrong\n\ntext\n```", "Right")
        self.assertTrue(out.startswith("# Right"))
        self.assertNotIn("```", out)
        self.assertNotIn("x: 1", out)

    def test_extract_json(self):
        self.assertEqual(L.extract_json('Sure!\n```json\n{"a": 1}\n```'), {"a": 1})

    def test_html_to_text(self):
        html = "<html><body><nav>menu</nav><article><h2>Hi</h2><p>Some <b>bold</b> text that is long enough.</p>" \
               "<pre>x = 1</pre></article><script>evil()</script></body></html>"
        text = L.html_to_text(L.extract_main_html(html))
        self.assertIn("## Hi", text)
        self.assertIn("**bold**", text)
        self.assertIn("```\nx = 1\n```", text)
        self.assertNotIn("evil", text)


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv, url = fake_llm.start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.vault = L.init_vault(Path(cls.tmp.name) / "vault")
        cfg = json.loads((cls.vault.root / "wisewiki.json").read_text())
        cfg.update({"base_url": url, "model": "fake"})
        (cls.vault.root / "wisewiki.json").write_text(json.dumps(cfg))

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()

    def test_1_ingest_with_topic(self):
        pending = self.vault.pending_raws()
        self.assertEqual(len(pending), 1)
        res = L.ingest(self.vault, pending[0], quiet, topic="Knowledge Bases")
        self.assertEqual(res["source"], "The LLM Wiki Pattern")
        self.assertEqual(self.vault.pending_raws(), [])
        meta, body = self.vault.read_page(self.vault.find("LLM Wiki"))
        self.assertEqual(meta["type"], "concept")
        self.assertIn("The LLM Wiki Pattern", meta["sources"])
        self.assertIn("Knowledge Bases", meta["topics"])
        self.assertIn("[[The LLM Wiki Pattern]]", body)  # provenance is guaranteed by code
        hub = self.vault.find("Knowledge Bases")
        self.assertIsNotNone(hub)
        self.assertIn("[[LLM Wiki]]", hub.read_text())
        index = (self.vault.wiki / "index.md").read_text()
        self.assertIn("[[Andrej Karpathy]]", index)
        self.assertIn("ingest | The LLM Wiki Pattern", (self.vault.wiki / "log.md").read_text())

    def test_2_query_and_file_answer(self):
        res = L.query(self.vault, "How does the LLM wiki differ from RAG?", save=True, log=quiet)
        self.assertIn("[[LLM Wiki]]", res["answer"])
        self.assertEqual(res["saved"], "LLM Wiki vs RAG")
        meta, _ = self.vault.read_page(self.vault.find("LLM Wiki vs RAG"))
        self.assertEqual(meta["type"], "analysis")

    def test_3_lint_fix_creates_stubs(self):
        res = L.lint(self.vault, fix=True, use_llm=False, log=quiet)
        self.assertGreaterEqual(res["broken"], 1)
        meta, _ = self.vault.read_page(self.vault.find("Not Yet Written"))
        self.assertEqual(str(meta.get("stub")).lower(), "true")

    def test_4_clip(self):
        dest, updated = L.save_clip(self.vault, {"title": "A clipped page", "url": "https://example.com/a",
                                                 "markdown": "# Hello\n\nworld", "topic": "Web", "notes": "why I saved it"})
        self.assertFalse(updated)
        text = dest.read_text()
        self.assertTrue(dest.is_relative_to(self.vault.raw / "web"))
        self.assertIn("source_url", text)
        self.assertIn("> [!note] My notes", text)
        self.assertIn(dest, self.vault.pending_raws())


class ProviderManagement(unittest.TestCase):
    """Add / edit / remove providers, local and cloud, and switch the default local server."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")

    def tearDown(self):
        self.tmp.cleanup()

    def provs(self):
        return L.providers(self.vault.config(), self.vault)

    def test_add_local_and_cloud_from_templates(self):
        L.add_provider(self.vault, "lmstudio", "lmstudio", {"model": "qwen2.5-14b"})
        L.add_provider(self.vault, "gemini", "gemini")
        p = self.provs()
        self.assertFalse(p["lmstudio"]["cloud"])
        self.assertEqual(p["lmstudio"]["base_url"], "http://127.0.0.1:1234/v1")
        self.assertTrue(p["gemini"]["cloud"])
        self.assertEqual(p["gemini"]["api_key_env"], "GEMINI_API_KEY")
        L.add_provider(self.vault, "work-gw", "custom", {"base_url": "https://llm.example.com/v1", "model": "m"})
        self.assertEqual(self.provs()["work-gw"]["api_key_env"], "WORK_GW_API_KEY")   # remote URL → needs a key
        with self.assertRaises(ValueError):
            L.add_provider(self.vault, "lmstudio", "lmstudio")                      # already there
        for bad in ("local", "Bad Name", "hybrid"):
            with self.assertRaises(ValueError):
                L.add_provider(self.vault, bad, "custom", {"base_url": "http://127.0.0.1:1/v1"})
        with self.assertRaises(ValueError):
            L.add_provider(self.vault, "x", "custom", {"base_url": "ftp://nope"})

    def test_remove_preset_cleans_routing_and_can_be_readded(self):
        L.save_config(self.vault, {"cloud_provider": "claude", "routing": {"plan": "claude", "write": ["claude", "openai", "local"],
                                                                            "answer": "auto:claude"}})
        L.save_secret(self.vault, "ANTHROPIC_API_KEY", "sk-test")
        r = L.remove_provider(self.vault, "claude", forget_key=True)
        self.assertNotIn("claude", self.provs())
        cfg = self.vault.config()
        self.assertEqual(cfg["cloud_provider"], "openai")
        self.assertNotIn("plan", cfg["routing"])
        self.assertEqual(cfg["routing"]["write"], ["openai", "local"])
        self.assertNotIn("answer", cfg["routing"])
        self.assertTrue(r["key_forgotten"])
        self.assertNotIn("ANTHROPIC_API_KEY", self.vault.secrets())
        L.add_provider(self.vault, "claude", "claude")
        self.assertIn("claude", self.provs())
        with self.assertRaises(ValueError):
            L.remove_provider(self.vault, "local")

    def test_removing_every_cloud_provider_keeps_modes_local(self):
        for n in ("claude", "openai", "grok"):
            L.remove_provider(self.vault, n)
        cfg = self.vault.config()
        self.assertEqual(cfg["cloud_provider"], "")
        self.assertEqual(set(L.profile_routing({**cfg, "profile": "hybrid"}).values()), {"local"})

    def test_switch_default_local_server_and_back(self):
        L.add_provider(self.vault, "lmstudio", "lmstudio")
        with self.assertRaises(ValueError):
            L.use_local_provider(self.vault, "lmstudio")                     # no model yet
        L.update_provider(self.vault, "lmstudio", {"model": "qwen2.5-14b"})
        L.use_local_provider(self.vault, "lmstudio")
        cfg, p = self.vault.config(), self.provs()
        self.assertEqual((cfg["backend"], cfg["base_url"], cfg["model"]), ("openai", "http://127.0.0.1:1234/v1", "qwen2.5-14b"))
        self.assertIn("ollama", p)                                           # the old default is kept by name
        self.assertEqual(p["ollama"]["base_url"], L.DEFAULT_CONFIG["base_url"])
        L.update_provider(self.vault, "lmstudio", {"model": "llama-3.3-8b"})  # edits follow into the default
        self.assertEqual(self.vault.config()["model"], "llama-3.3-8b")
        L.use_local_provider(self.vault, "ollama")
        self.assertEqual(self.vault.config()["backend"], "ollama")
        with self.assertRaises(ValueError):
            L.use_local_provider(self.vault, "openai")                       # cloud can't be the local default

    def test_versioned_base_urls(self):
        self.assertTrue(L.has_version("https://generativelanguage.googleapis.com/v1beta/openai"))
        self.assertTrue(L.has_version("http://127.0.0.1:1234/v1/"))
        self.assertFalse(L.has_version("http://127.0.0.1:1234"))


class Providers(unittest.TestCase):
    """Cloud routing, Anthropic/OpenAI dialects, private topics and fallback — all against the fake server."""

    def setUp(self):
        self.srv, url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        cfg = json.loads((self.vault.root / "wisewiki.json").read_text())
        cfg.update({"base_url": url, "model": "fake",
                    "providers": {"claude": {"base_url": url, "cloud": True},
                                  "openai": {"base_url": url + "/v1", "cloud": True},
                                  "grok": {"base_url": url + "/v1", "cloud": True, "api_key_env": "WISEWIKI_TEST_NO_SUCH_KEY"}},
                    "routing": {"plan": "claude", "write": "claude", "source": "openai", "answer": "claude"},
                    "private_topics": ["Personal"]})
        (self.vault.root / "wisewiki.json").write_text(json.dumps(cfg))
        (self.vault.root / ".secrets.json").write_text(json.dumps({"ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test2"}))

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def paths(self):
        return [c["path"] for c in self.srv.calls]

    def test_routing_uses_each_dialect(self):
        res = L.ingest(self.vault, self.vault.pending_raws()[0], quiet)
        self.assertIn("/v1/messages", self.paths())          # plan + write → Claude
        self.assertIn("/v1/chat/completions", self.paths())  # source → OpenAI-compatible
        msg = next(c for c in self.srv.calls if c["path"] == "/v1/messages")
        self.assertEqual(msg["headers"].get("x-api-key"), "sk-test")
        self.assertEqual(msg["headers"].get("anthropic-version"), L.ANTHROPIC_VERSION)
        self.assertNotIn("temperature", msg["body"])
        oa = next(c for c in self.srv.calls if c["path"] == "/v1/chat/completions")
        self.assertEqual(oa["headers"].get("authorization"), "Bearer sk-test2")
        self.assertNotIn("temperature", oa["body"])          # not sent to cloud models by default
        self.assertIn("claude", res["usage"])
        self.assertIn("$", res["usage"])                     # cost estimate from preset prices

    def test_override_forces_one_provider(self):
        L.ingest(self.vault, self.vault.pending_raws()[0], quiet, llm="local")
        self.assertTrue(all(p == "/api/chat" for p in self.paths()))

    def test_private_topic_never_leaves_machine(self):
        f = self.vault.raw / "recipes.md"
        f.write_text("# Secret recipe\n\nGrandma's sauce.")
        L.ingest(self.vault, f, quiet, topic="Personal")
        self.assertTrue(all(p == "/api/chat" for p in self.paths()), self.paths())
        meta, _ = self.vault.read_page(self.vault.find("Secret Sauce"))
        self.assertEqual(str(meta.get("private")).lower(), "true")
        # a later cloud query must not receive the private page
        self.srv.calls.clear()
        res = L.query(self.vault, "what sauce?", log=quiet)
        self.assertNotIn("Secret Sauce", res["pages"])
        for c in self.srv.calls:
            if c["path"] != "/api/chat":
                self.assertNotIn("Grandma", json.dumps(c["body"]))
                self.assertNotIn("Secret Sauce", json.dumps(c["body"]))

    def test_missing_key_falls_back_to_local(self):
        L.ingest(self.vault, self.vault.pending_raws()[0], quiet, llm="grok")
        self.assertTrue(all(p == "/api/chat" for p in self.paths()))

    def test_unknown_provider_is_an_error(self):
        with self.assertRaises(L.LLMError):
            L.Router(self.vault, override="nope")


class Switching(unittest.TestCase):
    """Profiles (local/auto/hybrid/cloud), fallback chains, spend cap and settings persistence."""

    def setUp(self):
        self.srv, url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        cfg = json.loads((self.vault.root / "wisewiki.json").read_text())
        cfg.update({"base_url": url, "model": "fake", "max_source_chars": 2000,
                    "providers": {"claude": {"base_url": url, "cloud": True},
                                  "openai": {"base_url": url + "/v1", "cloud": True},
                                  "grok": {"base_url": url + "/v1", "cloud": True, "api_key_env": "WISEWIKI_TEST_NO_SUCH_KEY"}}})
        (self.vault.root / "wisewiki.json").write_text(json.dumps(cfg))
        L.save_secret(self.vault, "ANTHROPIC_API_KEY", "sk-test")
        self.src = self.vault.pending_raws()[0]           # the bundled sample (~2.4k chars)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def used(self):
        return {c["path"] for c in self.srv.calls}

    def test_local_profile(self):
        L.save_config(self.vault, {"profile": "local"})
        L.ingest(self.vault, self.src, quiet)
        self.assertEqual(self.used(), {"/api/chat"})

    def test_hybrid_profile(self):
        L.save_config(self.vault, {"profile": "hybrid", "cloud_provider": "claude"})
        L.ingest(self.vault, self.src, quiet)
        writes = [c for c in self.srv.calls if 'PAGE: "' in c["body"]["messages"][-1]["content"]
                  and not c["body"]["messages"][-1]["content"].startswith("Write the summary page")]
        self.assertTrue(writes and all(c["path"] == "/v1/messages" for c in writes))   # write → claude
        sources = [c for c in self.srv.calls if c["body"]["messages"][-1]["content"].startswith("Write the summary page")]
        self.assertEqual(sources[0]["path"], "/api/chat")                            # source → local

    def test_auto_profile_switches_on_size(self):
        L.save_config(self.vault, {"profile": "auto", "max_source_chars": 100000})   # source fits locally
        L.ingest(self.vault, self.src, quiet)
        self.assertEqual(self.used(), {"/api/chat"})
        self.srv.calls.clear()
        big = self.vault.raw / "big.md"
        big.write_text("# Big\n\n" + "A long paragraph about the LLM wiki pattern. " * 200)   # ~9k chars
        L.save_config(self.vault, {"max_source_chars": 2000})                         # now too big for local
        L.ingest(self.vault, big, quiet)
        self.assertIn("/v1/messages", self.used())
        self.assertFalse(any("condensing" in c["body"]["messages"][-1]["content"] for c in self.srv.calls))

    def test_fallback_chain_skips_provider_without_key(self):
        L.save_config(self.vault, {"profile": "custom", "routing": {"write": ["grok", "claude", "local"]}})
        L.ingest(self.vault, self.src, quiet)
        self.assertIn("/v1/messages", self.used())             # grok skipped (no key) → claude

    def test_spend_cap_moves_to_local(self):
        L.save_config(self.vault, {"profile": "cloud", "max_cloud_usd_per_run": 0.000001})
        L.ingest(self.vault, self.src, quiet)
        claude_calls = [c for c in self.srv.calls if c["path"] == "/v1/messages"]
        self.assertEqual(len(claude_calls), 1)                 # first call spends past the cap
        self.assertIn("/api/chat", self.used())

    def test_override_with_profile_name(self):
        L.save_config(self.vault, {"profile": "local"})
        L.ingest(self.vault, self.src, quiet, llm="cloud")
        self.assertIn("/v1/messages", self.used())

    def test_save_config_validates(self):
        with self.assertRaises(ValueError):
            L.save_config(self.vault, {"api_key": "nope"})
        with self.assertRaises(ValueError):
            L.save_config(self.vault, {"profile": "turbo"})
        L.save_config(self.vault, {"providers": {"claude": {"model": "claude-opus-5-5"}}})
        self.assertEqual(L.providers(self.vault.config(), self.vault)["claude"]["model"], "claude-opus-5-5")
        self.assertEqual(L.providers(self.vault.config(), self.vault)["claude"]["api_key"], "sk-test")

    def test_list_models(self):
        prov = L.providers(self.vault.config(), self.vault)
        self.assertEqual(L.list_models(prov["local"]), ["fake:latest"])
        self.assertEqual(L.list_models(prov["claude"]), ["fake"])


class ServerGuards(unittest.TestCase):
    """The local server refuses cross-site writes (CSRF) and other hosts (DNS rebinding)."""

    @classmethod
    def setUpClass(cls):
        import socket
        import urllib.request
        cls.tmp = tempfile.TemporaryDirectory()
        cls.vault = L.init_vault(Path(cls.tmp.name) / "vault")
        s = socket.socket(); s.bind(("127.0.0.1", 0)); cls.port = s.getsockname()[1]; s.close()
        from http.server import ThreadingHTTPServer
        import threading
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", cls.port), L.make_handler(cls.vault, cls.port))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def post(self, path, body, headers):
        import urllib.request
        import urllib.error
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body.encode(), headers=headers, method="POST")
        try:
            with self.opener.open(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_text_plain_post_refused(self):
        self.assertEqual(self.post("/api/config", '{"profile":"cloud"}', {"Content-Type": "text/plain"}), 415)

    def test_foreign_origin_refused(self):
        self.assertEqual(self.post("/api/config", '{"profile":"cloud"}',
                                   {"Content-Type": "application/json", "Origin": "https://evil.example"}), 403)

    def test_same_origin_json_allowed(self):
        self.assertEqual(self.post("/api/config", '{"profile":"hybrid"}',
                                   {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"}), 200)
        self.assertEqual(self.vault.config()["profile"], "hybrid")


class Metering(unittest.TestCase):
    """Every call lands in the usage ledger with the provider's own token counts and a cost."""

    def setUp(self):
        self.srv, url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        cfg = json.loads((self.vault.root / "wisewiki.json").read_text())
        cfg.update({"base_url": url, "model": "fake",
                    "providers": {"claude": {"base_url": url, "cloud": True},
                                  "openai": {"base_url": url + "/v1", "cloud": True},
                                  "grok": {"base_url": url + "/v1", "cloud": True}}})
        (self.vault.root / "wisewiki.json").write_text(json.dumps(cfg))
        for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY"):
            L.save_secret(self.vault, k, "sk-test")
        self.src = self.vault.pending_raws()[0]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def recs(self):
        return L.Meter(self.vault).records()

    def test_every_call_is_metered(self):
        L.save_config(self.vault, {"profile": "hybrid", "cloud_provider": "claude"})
        res = L.ingest(self.vault, self.src, quiet)
        recs = self.recs()
        self.assertEqual(len(recs), len(self.srv.calls))
        self.assertEqual({r["run"] for r in recs}.__len__(), 1)
        claude = [r for r in recs if r["provider"] == "claude"]
        self.assertTrue(claude)
        self.assertEqual(claude[0]["in"], 100)
        self.assertEqual(claude[0]["out"], 20)
        self.assertAlmostEqual(claude[0]["usd"], (100 * 2 + 20 * 10) / 1e6)   # claude-sonnet-5-5 list price
        local = [r for r in recs if r["provider"] == "local"]
        self.assertTrue(local and all(r["usd"] == 0 for r in local))
        self.assertEqual({r["task"] for r in claude}, {"plan", "write", "relate"})
        self.assertIn("$", res["usage"])

    def test_xai_exact_cost_and_reasoning(self):
        L.ingest(self.vault, self.src, quiet, llm="grok")
        g = [r for r in self.recs() if r["provider"] == "grok"][0]
        self.assertTrue(g["exact"])
        self.assertAlmostEqual(g["usd"], 0.0012345678)
        self.assertEqual(g["out"], 10 + 30)           # reasoning billed on top
        self.assertEqual(g["reasoning"], 30)

    def test_openai_cached_and_reasoning_inside(self):
        L.ingest(self.vault, self.src, quiet, llm="openai")
        o = [r for r in self.recs() if r["provider"] == "openai"][0]
        self.assertEqual((o["in"], o["cache_read"], o["out"]), (30, 20, 10))
        self.assertAlmostEqual(o["usd"], (30 * 2 + 20 * 2 * 0.1 + 10 * 10) / 1e6)

    def test_unknown_model_is_flagged_unpriced(self):
        L.save_config(self.vault, {"providers": {"openai": {"model": "brand-new-model"}}})
        L.ingest(self.vault, self.src, quiet, llm="openai")
        u = L.usage_summary(self.vault, "all")
        self.assertGreater(u["total"]["unpriced"], 0)
        L.save_config(self.vault, {"prices": {"brand-new-model": [1, 2]}})
        self.assertEqual(L.price_for(self.vault.config(), {}, "brand-new-model"), [1.0, 2.0])

    def test_monthly_budget_stops_cloud(self):
        L.Meter(self.vault).record(run="old", op="ingest", task="write", provider="claude", model="x", cloud=True,
                                    usd=5.0, **{"in": 0, "out": 0})
        L.save_config(self.vault, {"profile": "cloud", "budget": {"monthly_usd": 5}})
        logs = []
        L.ingest(self.vault, self.src, logs.append)
        self.assertEqual({c["path"] for c in self.srv.calls}, {"/api/chat"})
        self.assertTrue(any("monthly budget" in l for l in logs))

    def test_summary_and_csv(self):
        L.save_config(self.vault, {"profile": "hybrid"})
        L.ingest(self.vault, self.src, quiet)
        L.query(self.vault, "what is the llm wiki?", log=quiet)
        u = L.usage_summary(self.vault, "month")
        self.assertEqual(set(u["by_op"]), {"ingest", "query"})
        self.assertEqual(len(u["runs"]), 2)
        self.assertGreater(u["total"]["usd"], 0)
        self.assertTrue(0 < u["cloud_share"] < 1)
        csv_text = L.usage_csv(self.vault)
        self.assertTrue(csv_text.startswith("ts,run,op"))
        self.assertEqual(csv_text.count("\n"), len(self.recs()) + 1)

    def test_failed_calls_are_recorded(self):
        L.save_config(self.vault, {"providers": {"claude": {"base_url": "http://127.0.0.1:9", "cloud": True}},
                                   "profile": "cloud"})
        L.ingest(self.vault, self.src, quiet)
        failed = [r for r in self.recs() if not r["ok"]]
        self.assertTrue(failed and failed[0]["provider"] == "claude" and "error" in failed[0])


class NotebooksAndTopics(unittest.TestCase):
    """Separate notebooks per domain; topic rename / untag / delete (to trash) / move; full restore."""

    def setUp(self):
        self.srv, url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = L.Library(self.tmp.name)
        self.main = self.lib.vault()                       # "Main" notebook at <home>/vault
        L.init_vault(self.main.root)
        cfg = json.loads((self.main.root / "wisewiki.json").read_text())
        cfg.update({"base_url": url, "model": "fake", "profile": "local"})
        (self.main.root / "wisewiki.json").write_text(json.dumps(cfg))
        L.ingest(self.main, self.main.pending_raws()[0], quiet, topic="Knowledge Bases")
        t = self.main.raw / "t.md"
        t.write_text("# Transformers\n\nKarpathy explains transformers. RAG too.")
        L.ingest(self.main, t, quiet, topic="Transformers")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def topics(self, v):
        return L.topics(v)

    def test_notebooks_are_separate_but_share_keys_usage_and_budget(self):
        slug = self.lib.create("ML Research", "Papers about deep learning", template=self.main)
        ml = self.lib.vault(slug)
        self.assertEqual(ml.pending_raws(), [])                         # no sample source in new notebooks
        self.assertIn("Papers about deep learning", (ml.root / "AGENTS.md").read_text())
        self.assertEqual(json.loads((ml.root / "wisewiki.json").read_text())["model"], "fake")   # settings copied
        L.save_secret(ml, "ANTHROPIC_API_KEY", "sk-shared")
        self.assertEqual(self.main.secrets()["ANTHROPIC_API_KEY"], "sk-shared")                # keys shared
        L.save_config(ml, {"budget": {"monthly_usd": 7}})
        self.assertEqual(self.main.config()["budget"]["monthly_usd"], 7)                      # budget shared
        self.assertEqual(L.Meter(ml).path, L.Meter(self.main).path)                           # one usage ledger
        self.assertTrue(all(r.get("notebook") == "main" for r in L.Meter(self.main).records()))
        self.assertEqual(self.lib.use("ML Research"), "ml-research")
        self.assertEqual(self.lib.vault().root, ml.root)
        with self.assertRaises(ValueError):
            self.lib.create("ml research")                                # names are unique
        folder = self.lib.remove("ml-research")
        self.assertTrue(folder.exists())                                  # unregister keeps files
        self.assertEqual(self.lib.active(), "main")

    def test_rename_and_merge(self):
        L.rename_topic(self.main, "Transformers", "Deep Learning", log=quiet)
        self.assertIn("Deep Learning", self.topics(self.main))
        self.assertNotIn("Transformers", self.topics(self.main))
        L.rename_topic(self.main, "Deep Learning", "Knowledge Bases", log=quiet)      # merge
        self.assertEqual(list(self.topics(self.main)), ["Knowledge Bases"])

    def test_untag_keeps_pages_and_restore_retags(self):
        before = len(self.main.page_meta_all())
        r = L.untag_topic(self.main, "Transformers", log=quiet)
        self.assertNotIn("Transformers", self.topics(self.main))
        self.assertEqual(len(self.main.page_meta_all()), before - 1)              # only the hub page went
        L.restore_trash(self.main, r["trash"])
        self.assertIn("Transformers", self.topics(self.main))

    def test_delete_topic_content_and_full_restore(self):
        src = next(pg["title"] for pg in self.main.page_meta_all() if pg["meta"].get("raw") == "raw/t.md")
        plan = L.plan_topic_delete(self.main, "Transformers")
        self.assertIn(src, plan["delete"])                                        # its source page
        self.assertTrue(set(plan["keep"]) >= {"LLM Wiki", "Andrej Karpathy"})     # shared with the other topic
        self.assertEqual(plan["raws"], ["raw/t.md"])
        snapshot = {p: p.read_text() for p in self.main.wiki.rglob("*.md")}
        r = L.delete_topic(self.main, "Transformers", log=quiet)
        self.assertIsNone(self.main.find(src))
        self.assertFalse((self.main.raw / "t.md").exists())
        meta, body = self.main.read_page(self.main.find("Andrej Karpathy"))
        self.assertNotIn(src, meta.get("sources") or [])
        self.assertNotIn(f"[[{src}]]", body)
        self.assertNotIn("Transformers", meta.get("topics") or [])
        L.restore_trash(self.main, r["trash"])
        self.assertTrue((self.main.raw / "t.md").exists())
        for p, text in snapshot.items():
            if p.stem not in ("index", "log"):
                self.assertEqual(p.read_text(), text, p.name)                         # exactly as before

    def test_move_topic_to_new_notebook(self):
        ml = self.lib.vault(self.lib.create("ML Research", template=self.main))
        L.move_topic(self.main, "Transformers", ml, log=quiet)
        self.assertEqual(list(self.topics(ml)), ["Transformers"])                 # only that topic over there
        self.assertNotIn("Transformers", self.topics(self.main))
        self.assertTrue((ml.raw / "t.md").exists())
        for pg in ml.page_meta_all():
            self.assertTrue(set(pg["meta"].get("sources") or []) <= {p["title"] for p in ml.page_meta_all()})

    def test_reclip_updates_snapshot_per_notebook(self):
        url = "https://Example.com/post/?utm_source=x#top"
        first, up1 = L.save_clip(self.main, {"title": "Post", "url": url, "markdown": "version one", "tags": ["a"],
                                              "topic": "Web"})
        L.ingest(self.main, first, quiet)
        n_sources = sum(pg["meta"].get("type") == "source" for pg in self.main.page_meta_all())
        again, up2 = L.save_clip(self.main, {"title": "Post (new title)", "url": "https://www.example.com/post",
                                             "markdown": "version two", "tags": ["b"]})
        self.assertFalse(up1)
        self.assertTrue(up2)
        self.assertEqual(first, again)                                   # same file, no "-1" copy
        self.assertEqual(len(list((self.main.raw / "web").glob("*.md"))), 1)
        text = again.read_text()
        self.assertIn("version two", text)
        self.assertNotIn("version one", text)
        meta, _ = L.parse_frontmatter(text)
        self.assertEqual(meta.get("topic"), "Web")                       # kept from the first clip
        self.assertEqual(meta.get("tags"), ["a", "b"])
        self.assertTrue(meta.get("updated"))
        L.ingest(self.main, again, quiet)                                # re-compiles into the same source page
        self.assertEqual(n_sources, sum(pg["meta"].get("type") == "source" for pg in self.main.page_meta_all()))
        self.assertEqual(L.fetch_url(self.main, "http://example.com/post/", log=quiet), first)   # URL ingest reuses it too
        ml = self.lib.vault(self.lib.create("ML Research", template=self.main))
        other, up3 = L.save_clip(ml, {"title": "Post", "url": url, "markdown": "version one"})
        self.assertFalse(up3)                                            # another notebook keeps its own snapshot
        self.assertTrue(other.is_relative_to(ml.raw))

    def test_move_with_reingest(self):
        ml = self.lib.vault(self.lib.create("ML Research", template=self.main))
        r = L.move_topic(self.main, "Transformers", ml, copy=True, reingest=True, log=quiet)
        self.assertTrue(r["reingested"])
        self.assertTrue(any(pg["meta"].get("raw") == "raw/t.md" for pg in ml.page_meta_all()))
        self.assertIn("Transformers", self.topics(self.main))                     # copy keeps the original


def _zip(path, files):
    import zipfile
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


P_NS = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{}</Relationships>'


class Readers(unittest.TestCase):
    """pptx / xlsx / epub / docx readers, and OCR for scanned PDFs and images (tesseract or a vision model)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_pptx_slides_tables_and_notes(self):
        slide = lambda body: f'<p:sld {P_NS}><p:cSld><p:spTree>{body}</p:spTree></p:cSld></p:sld>'
        sp = lambda txt: f'<p:sp><p:txBody><a:p><a:r><a:t>{txt}</a:t></a:r></a:p></p:txBody></p:sp>'
        tbl = '<p:graphicFrame><a:graphic><a:graphicData><a:tbl><a:tr><a:tc><a:txBody><a:p><a:r><a:t>Metric</a:t></a:r></a:p></a:txBody></a:tc><a:tc><a:txBody><a:p><a:r><a:t>Value</a:t></a:r></a:p></a:txBody></a:tc></a:tr><a:tr><a:tc><a:txBody><a:p><a:r><a:t>ARR</a:t></a:r></a:p></a:txBody></a:tc><a:tc><a:txBody><a:p><a:r><a:t>2M</a:t></a:r></a:p></a:txBody></a:tc></a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
        f = _zip(self.d / "deck.pptx", {
            "ppt/presentation.xml": f'<p:presentation {P_NS}><p:sldIdLst><p:sldId id="257" r:id="rId3"/><p:sldId id="256" r:id="rId2"/></p:sldIdLst></p:presentation>',
            "ppt/_rels/presentation.xml.rels": REL.format('<Relationship Id="rId2" Target="slides/slide1.xml"/><Relationship Id="rId3" Target="slides/slide2.xml"/>'),
            "ppt/slides/slide1.xml": slide(sp("Numbers") + tbl),
            "ppt/slides/slide2.xml": slide(sp("Plan") + sp("Hire two engineers")),
            "ppt/slides/_rels/slide2.xml.rels": REL.format('<Relationship Id="rId1" Target="../notesSlides/notesSlide1.xml"/>'),
            "ppt/notesSlides/notesSlide1.xml": slide(sp("Mention the budget")),
        })
        text = L.read_source(f)
        self.assertLess(text.index("Slide 1: Plan"), text.index("Slide 2: Numbers"))      # presentation order, not file names
        self.assertIn("Hire two engineers", text)
        self.assertIn("Speaker notes: Mention the budget", text)
        self.assertIn("| Metric | Value |\n|---|---|\n| ARR | 2M |", text)

    def test_xlsx_sheets_as_tables(self):
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
        f = _zip(self.d / "book.xlsx", {
            "xl/workbook.xml": f'<workbook {ns}><sheets><sheet name="Budget" sheetId="1" r:id="rId1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": REL.format('<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'),
            "xl/sharedStrings.xml": f'<sst {ns}><si><t>Item</t></si><si><t>Cost</t></si><si><t>GPU | big</t></si></sst>',
            "xl/worksheets/sheet1.xml": f'<worksheet {ns}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                                         f'<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>1200.5</v></c><c r="D2" t="b"><v>1</v></c></row></sheetData></worksheet>',
        })
        text = L.read_source(f)
        self.assertIn("## Sheet: Budget", text)
        self.assertIn("| Item | Cost |  |  |", text)
        self.assertIn("| GPU \\| big | 1200.5 |  | TRUE |", text)

    def test_epub_spine_order(self):
        f = _zip(self.d / "book.epub", {
            "META-INF/container.xml": '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>',
            "OEBPS/content.opf": '<package xmlns="http://www.idpf.org/2007/opf"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Tiny Book</dc:title></metadata>'
                                 '<manifest><item id="b" href="t/b.xhtml" media-type="application/xhtml+xml"/><item id="a" href="t/a.xhtml" media-type="application/xhtml+xml"/></manifest>'
                                 '<spine><itemref idref="a"/><itemref idref="b"/></spine></package>',
            "OEBPS/t/a.xhtml": "<html><body><h1>One</h1><p>It begins.</p></body></html>",
            "OEBPS/t/b.xhtml": "<html><body><h1>Two</h1><p>It ends.</p></body></html>",
        })
        text = L.read_source(f)
        self.assertTrue(text.startswith("# Tiny Book"))
        self.assertLess(text.index("It begins."), text.index("It ends."))

    def test_docx_headings(self):
        w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        f = _zip(self.d / "doc.docx", {"word/document.xml": f'<w:document {w}><w:body>'
               '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Intro</w:t></w:r></w:p>'
               '<w:p><w:r><w:t>Hello </w:t></w:r><w:r><w:t>world.</w:t></w:r></w:p></w:body></w:document>'})
        self.assertEqual(L.read_source(f), "## Intro\n\nHello world.")

    def test_bad_file_is_a_clear_error(self):
        f = self.d / "broken.pptx"
        f.write_bytes(b"not a zip")
        with self.assertRaises(SystemExit):
            L.read_source(f)

    def test_image_ocr_with_vision_model(self):
        srv, url = fake_llm.start()
        try:
            vault = L.init_vault(self.d / "v")
            L.add_provider(vault, "vision", "custom", {"base_url": url + "/v1", "model": "qwen-vl"})
            L.save_config(vault, {"ocr": "llm", "ocr_provider": "vision"})
            img = self.d / "scan.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            self.assertIn("attention is all you need", L.read_source(img, vault, quiet))
            sent = srv.calls[-1]["body"]["messages"][-1]["content"]
            self.assertTrue(any(x.get("type") == "image_url" and x["image_url"]["url"].startswith("data:image/png;base64,") for x in sent))
            with self.assertRaises(SystemExit):                                       # private source + cloud OCR model: refused
                L.add_provider(vault, "cloudvision", "custom", {"base_url": url + "/v1", "model": "m", "cloud": True})
                L.save_secret(vault, "CLOUDVISION_API_KEY", "k")
                L.save_config(vault, {"ocr_provider": "cloudvision"})
                L.read_source(img, vault, quiet, private=True)
            self.assertTrue(img.relative_to(self.d))
        finally:
            srv.shutdown()
            srv.server_close()

    @unittest.skipUnless(shutil.which("tesseract"), "tesseract not installed")
    def test_scanned_pdf_with_tesseract(self):
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            self.skipTest("Pillow not installed")
        img = Image.new("RGB", (1400, 400), "white")
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 56)
        except OSError:
            font = ImageFont.load_default(size=56)
        ImageDraw.Draw(img).text((60, 140), "Scanned transformers page", fill="black", font=font)
        pdf = self.d / "scan.pdf"
        img.save(pdf)
        self.assertIn("transformers", L.read_source(pdf, None, quiet).lower())


class SearchIndexTests(unittest.TestCase):
    """SQLite FTS5 index: BM25 ranking, incremental updates, topic filter, and a trimmed catalog for big wikis."""

    @classmethod
    def setUpClass(cls):
        if not L.SearchIndex.available():
            raise unittest.SkipTest("SQLite without FTS5")
        cls.tmp = tempfile.TemporaryDirectory()
        self = cls
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        for i in range(600):                                         # a big wiki: the catalog no longer fits a prompt
            self.vault.write_page(f"Filler Topic {i:03d}", "concept", f"# Filler Topic {i:03d}\n\nGeneric notes about gardening, number {i}.",
                                  {"summary": f"Gardening note {i}"})
        self.vault.write_page("Zebra Crossing Safety", "concept", "# Zebra Crossing Safety\n\nPedestrians and traffic lights.",
                              {"summary": "How zebra crossings protect pedestrians", "topics": ["Cities"]})
        self.vault.write_page("Traffic Calming", "concept", "# Traffic Calming\n\nSpeed bumps slow cars near a zebra crossing.",
                              {"summary": "Slowing cars", "topics": ["Transport"]})
        self.vault.rebuild_index()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_bm25_prefers_title_and_filters_topic(self):
        hits = L.keyword_hits(self.vault, "how do zebra crossings work?", n=5)
        self.assertEqual(hits[0], "Zebra Crossing Safety")                      # stemming: crossings → crossing
        self.assertIn("Traffic Calming", hits)
        self.assertEqual(L.keyword_hits(self.vault, "zebra", topic="Transport"), ["Traffic Calming"])

    def test_incremental_updates(self):
        idx = L.SearchIndex(self.vault)
        idx.sync()
        self.vault.write_page("Quokka", "entity", "# Quokka\n\nA small marsupial.", {})
        self.assertEqual(L.keyword_hits(self.vault, "marsupial"), ["Quokka"])
        self.vault.find("Quokka").unlink()
        self.assertEqual(L.keyword_hits(self.vault, "marsupial"), [])
        self.assertEqual(idx.sync(), (0, 0))                                     # nothing left to do

    def test_big_catalog_is_trimmed_to_relevant_lines(self):
        cfg = self.vault.config()
        full = self.vault.index_text(limit=10 ** 9)
        self.assertGreater(len(full), 9000)
        self.assertNotIn("Zebra Crossing Safety", full[:9000])                  # the old cut-off would have lost it
        trimmed = L.relevant_index(self.vault, "zebra crossings and pedestrians", cfg)
        self.assertLessEqual(len(trimmed), 9000)
        self.assertIn("[[Zebra Crossing Safety]]", trimmed.split("\n")[1])       # best match first

    def test_viewer_search_is_and_with_prefix(self):
        res = L.SearchIndex(self.vault).search("zebra pedes", kinds=("page", "raw"), mode="and", snippets=True)
        self.assertEqual(res[0]["title"], "Zebra Crossing Safety")
        self.assertNotIn("Traffic Calming", [r["title"] for r in res])          # every word must match
        self.assertIn("Pedestrians", res[0]["snippet"])


class QuietServer(unittest.TestCase):
    """A browser hanging up mid-request (WinError 10053, broken pipe) must not print a traceback."""

    def test_client_gone_is_silent_other_errors_are_not(self):
        import contextlib
        import io
        srv = L.QuietHTTPServer(("127.0.0.1", 0), L.make_handler(L.init_vault(Path(tempfile.mkdtemp()) / "v"), 0))
        try:
            for exc, noisy in ((ConnectionAbortedError(10053, "aborted"), False), (BrokenPipeError(), False), (ValueError("bug"), True)):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    try:
                        raise exc
                    except Exception:
                        srv.handle_error(None, ("127.0.0.1", 1))
                self.assertEqual(bool(err.getvalue()), noisy, type(exc).__name__)
        finally:
            srv.server_close()


class ChatHistory(unittest.TestCase):
    """Asks, additions and health checks are recorded as chat threads with their outcome."""

    @classmethod
    def setUpClass(cls):
        import socket
        import threading
        import urllib.request
        cls.srv, url = fake_llm.start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.vault = L.init_vault(Path(cls.tmp.name) / "vault")
        L.save_config(cls.vault, {"backend": "openai", "base_url": url + "/v1", "model": "fake"})
        s = socket.socket(); s.bind(("127.0.0.1", 0)); cls.port = s.getsockname()[1]; s.close()
        cls.httpd = L.QuietHTTPServer(("127.0.0.1", cls.port), L.make_handler(cls.vault, cls.port))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown(); cls.httpd.server_close()
        cls.srv.shutdown(); cls.srv.server_close()
        cls.tmp.cleanup()

    def call(self, path, body=None):
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Host": f"127.0.0.1:{self.port}"})
        with self.opener.open(req, timeout=20) as r:
            return json.loads(r.read())

    def wait(self, tid):
        import time
        for _ in range(400):
            th = self.call(f"/api/thread?id={tid}")
            if all(i["status"] != "running" for i in th["items"]):
                return th
            time.sleep(0.05)
        self.fail("job did not finish")

    def test_ingest_then_follow_up_questions_in_one_thread(self):
        tid = self.call("/api/ingest", {"all": True, "thread": "new"})["thread"]
        th = self.wait(tid)
        it = th["items"][0]
        self.assertEqual((it["kind"], it["status"]), ("ingest", "done"))
        src = it["result"]["sources"][0]
        self.assertTrue(src["source"])
        self.assertIn("LLM Wiki", src["created"] + src["updated"])
        self.assertTrue(it["log"])
        self.call("/api/query", {"question": "What is an LLM wiki?", "thread": tid})
        self.wait(tid)
        self.call("/api/query", {"question": "And how is it different?", "thread": tid})
        th = self.wait(tid)
        self.assertEqual([i["kind"] for i in th["items"]], ["ingest", "ask", "ask"])
        last = self.srv.calls[-1]["body"]["messages"][-1]["content"]
        self.assertIn("Earlier in this conversation", last)                   # follow-up carries the earlier Q/A
        self.assertIn("What is an LLM wiki?", last)
        ask = th["items"][1]
        self.assertFalse(ask["result"]["saved"])
        r = self.call("/api/threads", {"action": "save-answer", "id": tid, "item": ask["id"]})
        self.assertTrue(self.vault.find(r["saved"]))
        listing = self.call("/api/threads")["threads"]
        self.assertEqual(listing[0]["id"], tid)
        self.assertEqual(listing[0]["count"], 3)
        self.call("/api/threads", {"action": "rename", "id": tid, "title": "Research"})
        self.assertEqual(self.call(f"/api/thread?id={tid}")["title"], "Research")
        self.call("/api/threads", {"action": "delete", "id": tid})
        self.assertNotIn(tid, [x["id"] for x in self.call("/api/threads")["threads"]])

    def test_lint_and_failures_are_recorded(self):
        tid = self.call("/api/lint", {"thread": "new"})["thread"]
        self.assertEqual(self.wait(tid)["items"][0]["status"], "done")
        (self.vault.raw / "broken.pptx").write_bytes(b"not a zip")
        tid = self.call("/api/ingest", {"paths": ["raw/broken.pptx"], "thread": "new"})["thread"]
        res = self.wait(tid)["items"][0]["result"]["sources"][0]
        self.assertIn("failed", res)

    def test_scripts_without_a_thread_leave_no_history(self):
        import time
        before = len(self.call("/api/threads")["threads"])
        self.call("/api/lint", {})
        time.sleep(0.3)
        self.assertEqual(len(self.call("/api/threads")["threads"]), before)


class Embeddings(unittest.TestCase):
    """Optional meaning-based search: finds a page that shares no keywords with the question."""

    def setUp(self):
        if not L.SearchIndex.available():
            self.skipTest("SQLite without FTS5")
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "ollama", "base_url": self.url, "model": "fake"})
        self.vault.write_page("Automobile Maintenance", "concept", "# Automobile Maintenance\n\nServicing vehicles: oil, tyres, brakes.", {})
        for i in range(30):
            self.vault.write_page(f"Garden Note {i}", "concept", f"# Garden Note {i}\n\nTomatoes and look after soil {i}.", {})

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def test_meaning_finds_what_keywords_miss(self):
        q = "taking care of my car"
        self.assertNotIn("Automobile Maintenance", L.keyword_hits(self.vault, q, n=5))      # keywords alone miss it
        L.save_config(self.vault, {"embed_model": "fake-embed"})
        hits = L.keyword_hits(self.vault, q, n=5)
        self.assertIn("Automobile Maintenance", hits)
        self.assertTrue(any(c["path"].endswith("/api/embed") for c in self.srv.calls))
        idx = L.SearchIndex(self.vault)
        self.assertGreaterEqual(idx.vector_count(), 31)
        n_calls = len(self.srv.calls)
        self.assertEqual(idx.sync_vectors(), 0)                                    # nothing changed: no new embedding calls
        self.assertEqual(len(self.srv.calls), n_calls)
        self.vault.write_page("Physician Visits", "concept", "# Physician Visits\n\nWhen to see one.", {})
        self.assertEqual(idx.sync_vectors(), 1)                                    # only the new page
        self.assertEqual(idx.semantic("doctor appointment", n=1)[0][0], "Physician Visits")

    def test_falls_back_to_keywords_when_embedding_server_is_down(self):
        L.save_config(self.vault, {"embed_model": "fake-embed"})
        L.add_provider(self.vault, "deadembed", "custom", {"base_url": "http://127.0.0.1:9/v1", "model": "x"})
        L.save_config(self.vault, {"embed_provider": "deadembed"})
        self.assertTrue(L.keyword_hits(self.vault, "tomatoes soil", n=5)[0].startswith("Garden Note"))

    def test_private_pages_never_go_to_a_cloud_embedder(self):
        L.add_provider(self.vault, "cloudembed", "custom", {"base_url": self.url + "/v1", "model": "e", "cloud": True})
        L.save_secret(self.vault, "CLOUDEMBED_API_KEY", "k")
        L.save_config(self.vault, {"embed_model": "fake-embed", "embed_provider": "cloudembed", "private_topics": ["Health"]})
        self.vault.write_page("My Diagnosis", "concept", "# My Diagnosis\n\nPrivate.", {"topics": ["Health"]})
        L.SearchIndex(self.vault).sync_vectors()
        sent = json.dumps([c["body"] for c in self.srv.calls if c["path"].endswith("/embeddings")])
        self.assertNotIn("My Diagnosis", sent)
        self.assertIn("Automobile Maintenance", sent)


class OCRFallback(unittest.TestCase):
    """Pages Tesseract is unsure about (handwriting, poor scans) go to the vision model when one is set."""

    def setUp(self):
        self.srv, url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "v")
        L.add_provider(self.vault, "vision", "custom", {"base_url": url + "/v1", "model": "qwen-vl"})
        self.img = Path(self.tmp.name) / "note.png"
        self.img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        self._saved = (L.readers.ocr_engine, L.readers.tesseract_read)
        L.readers.ocr_engine = lambda cfg, vault=None: "tesseract"

    def tearDown(self):
        L.readers.ocr_engine, L.readers.tesseract_read = self._saved
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def read(self, conf, provider):
        L.readers.tesseract_read = lambda data, ext, cfg: ("tesseract words here", conf, 12)
        L.save_config(self.vault, {"ocr_provider": provider})
        logs = []
        text = L.read_source(self.img, self.vault, logs.append)
        return text, "\n".join(logs)

    def test_low_confidence_goes_to_the_vision_model(self):
        text, log = self.read(35.0, "vision")
        self.assertIn("attention is all you need", text)
        self.assertIn("35% sure → re-read with vision", log)

    def test_confident_pages_stay_with_tesseract(self):
        text, _ = self.read(91.0, "vision")
        self.assertEqual(text, "tesseract words here")
        self.assertFalse(self.srv.calls)

    def test_without_a_vision_model_the_text_is_kept_with_a_warning(self):
        text, log = self.read(35.0, "")
        self.assertEqual(text, "tesseract words here")
        self.assertIn("only 35% sure", log)


class RunRecords(unittest.TestCase):
    """Every ingest is checked by code, recorded, and can be undone exactly."""

    def setUp(self):
        self.srv, url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": url + "/v1", "model": "fake"})
        self.src = self.vault.raw / "llm-wiki-pattern.md"

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def state(self):
        return {p.relative_to(self.vault.root).as_posix(): p.read_text("utf8") for p in self.vault.wiki.rglob("*.md")
                if p.stem.lower() not in L.SPECIAL}

    def test_checks_record_and_catalogue(self):
        res = L.ingest(self.vault, self.src, quiet)
        names = {c["check"]: c for c in res["checks"]}
        for must in ("raw source is saved", "source page written", "every planned page exists", "frontmatter is valid",
                     "pages link back to their source", "catalogued in index.md and index.jsonl"):
            self.assertTrue(names[must]["ok"], must)
        self.assertFalse(names["links resolve"]["ok"])                      # the fake links to [[Not Yet Written]]
        self.assertEqual(names["links resolve"]["level"], "warn")
        rec = json.loads((self.vault.root / ".wisewiki" / "runs" / f"{res['run']}.json").read_text())
        self.assertEqual(rec["status"], "checked")
        self.assertEqual({Path(p["path"]).stem for p in rec["pages"]}, {res["source"], *res["created"]})
        self.assertTrue(all(not p["existed"] for p in rec["pages"]))
        cat = [json.loads(l) for l in (self.vault.wiki / "index.jsonl").read_text().splitlines()]
        row = next(r for r in cat if r["title"] == "LLM Wiki")
        self.assertEqual(row["type"], "concept")
        self.assertIn(res["source"], row["sources"])
        self.assertEqual(row["sha256"], L._sha(self.vault.root / row["path"]))
        self.assertEqual(L.list_runs(self.vault)[0]["id"], res["run"])

    def test_undo_restores_exactly(self):
        empty = self.state()
        first = L.ingest(self.vault, self.src, quiet)
        after_first = self.state()
        other = self.vault.raw / "second.md"
        other.write_text("# Second source\n\nMore about the LLM wiki pattern.")
        second = L.ingest(self.vault, other, quiet)
        self.assertTrue(second["updated"])                                   # it rewrote pages the first one made
        r = L.undo_run(self.vault, second["run"], log=quiet)
        self.assertTrue(r["ok"])
        self.assertEqual(self.state(), after_first)                          # byte-for-byte back to after the first run
        with self.assertRaises(ValueError):
            L.undo_run(self.vault, second["run"], log=quiet)                # already undone
        L.undo_run(self.vault, first["run"], log=quiet)
        self.assertEqual(self.state(), empty)
        self.assertTrue(self.src.exists())                                   # raw sources are never removed
        self.assertIn(self.src, self.vault.pending_raws())
        self.assertNotIn("LLM Wiki", (self.vault.wiki / "index.md").read_text())

    def test_undo_refuses_to_lose_later_edits_unless_forced(self):
        res = L.ingest(self.vault, self.src, quiet)
        page = self.vault.find("LLM Wiki")
        page.write_text(page.read_text() + "\nMy own note.\n")
        r = L.undo_run(self.vault, res["run"], log=quiet)
        self.assertFalse(r["ok"])
        self.assertIn(page.relative_to(self.vault.root).as_posix(), r["conflicts"])
        self.assertTrue(page.exists())
        r = L.undo_run(self.vault, res["run"], force=True, log=quiet)
        self.assertTrue(r["ok"])
        self.assertFalse(page.exists())
        kept = list((self.vault.root / ".wisewiki" / "runs" / res["run"] / "before-undo").glob("*LLM Wiki.md"))
        self.assertIn("My own note.", kept[0].read_text())                   # the edited version is kept aside

    def test_checks_catch_missing_pages(self):
        res = L.ingest(self.vault, self.src, quiet)
        fake = {**res, "created": res["created"] + ["Ghost Page"]}
        checks = {c["check"]: c for c in L.verify_ingest(self.vault, fake, [])}
        self.assertFalse(checks["every planned page exists"]["ok"])
        self.assertIn("Ghost Page", checks["every planned page exists"]["detail"])

    def test_cli_runs_and_undo_last(self):
        import contextlib, io
        os.environ["WISEWIKI_VAULT"] = str(self.vault.root)
        try:
            L.ingest(self.vault, self.src, quiet)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                L.main(["--vault", str(self.vault.root), "runs"])
                L.main(["--vault", str(self.vault.root), "undo", "last"])
            self.assertIn("✓ run-", out.getvalue())
            self.assertIn("undid", out.getvalue())
            self.assertFalse(self.vault.find("LLM Wiki"))
        finally:
            os.environ.pop("WISEWIKI_VAULT", None)


class Relationships(unittest.TestCase):
    """Typed links: the LLM proposes, code checks and applies (or queues for review), all kept for audit and undo."""

    def setUp(self):
        self.srv, url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": url + "/v1", "model": "fake"})
        self.src = self.vault.raw / "llm-wiki-pattern.md"

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def rels(self, title):
        return L.page_relations(self.vault.read_page(self.vault.find(title))[0])

    def test_proposals_are_checked_applied_and_kept(self):
        res = L.ingest(self.vault, self.src, quiet)
        self.assertEqual(res["relations"], {"applied": 2, "queued": 1, "invalid": 3})
        self.assertEqual(self.rels("Andrej Karpathy"), [{"type": "defines", "to": "LLM Wiki", "evidence": res["source"], "confidence": "high"}])
        self.assertEqual([r["type"] for r in self.rels("LLM Wiki")], ["contradicts"])          # the low-confidence "extends" waits
        rec = json.loads((self.vault.root / ".wisewiki" / "proposals" / f"{res['run']}.json").read_text())
        whys = [i["why"] for i in rec["items"] if i["status"] == "invalid"]
        self.assertTrue(any("not an allowed type" in w for w in whys))
        self.assertTrue(any("no page called [[Ghost Page]]" in w for w in whys))
        self.assertTrue(any("itself" in w for w in whys))
        self.assertTrue({c["check"]: c for c in res["checks"]}["relationships are valid"]["ok"])
        cat = {json.loads(l)["title"]: json.loads(l) for l in (self.vault.wiki / "index.jsonl").read_text().splitlines()}
        self.assertEqual(cat["Andrej Karpathy"]["relations"], [{"type": "defines", "to": "LLM Wiki"}])
        self.assertTrue(any(c["body"]["messages"][-1]["content"].count("TYPED relationships") for c in self.srv.calls))

    def test_review_queue_accept_and_reject(self):
        L.save_config(self.vault, {"relations": "review"})
        res = L.ingest(self.vault, self.src, quiet)
        self.assertEqual(res["relations"]["applied"], 0)
        q = L.list_proposals(self.vault)
        self.assertEqual(len(q), 3)
        self.assertEqual(self.rels("Andrej Karpathy"), [])
        first = next(x for x in q if x["type"] == "defines")
        L.decide_proposal(self.vault, first["run"], first["idx"], True)
        self.assertEqual(self.rels("Andrej Karpathy")[0]["to"], "LLM Wiki")
        other = next(x for x in q if x["type"] == "extends")
        self.assertEqual(L.decide_proposal(self.vault, other["run"], other["idx"], False)["status"], "rejected")
        with self.assertRaises(ValueError):
            L.decide_proposal(self.vault, other["run"], other["idx"], True)              # already decided
        self.assertEqual(len(L.list_proposals(self.vault)), 1)

    def test_undo_takes_links_with_it(self):
        res = L.ingest(self.vault, self.src, quiet)
        L.undo_run(self.vault, res["run"], log=quiet)
        rec = json.loads((self.vault.root / ".wisewiki" / "proposals" / f"{res['run']}.json").read_text())
        self.assertEqual({i["status"] for i in rec["items"]} - {"invalid"}, {"undone", "dropped"})
        self.assertEqual(L.list_proposals(self.vault), [])

    def test_off_and_custom_types(self):
        L.save_config(self.vault, {"relations": "off"})
        res = L.ingest(self.vault, self.src, quiet)
        self.assertEqual(res["relations"], {})
        self.assertFalse(any("TYPED relationships" in str(c["body"]) for c in self.srv.calls))
        L.save_config(self.vault, {"relations": "auto", "relation_types": {"defines": "explicitly defines"}})
        clean, why = L.check_proposal(self.vault, {"from": "LLM Wiki", "type": "supports", "to": "Andrej Karpathy"}, self.vault.config())
        self.assertIsNone(clean)
        self.assertIn("not an allowed type", why)


class Trust(unittest.TestCase):
    """Step 3: claim-level citations, page confidence and Lint 2.0 (severity + AUTO/SUGGEST/REVIEW, undoable fixes)."""

    def setUp(self):
        self.srv, url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": url + "/v1", "model": "fake"})
        self.src = self.vault.raw / "llm-wiki-pattern.md"

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def test_citations_normalize_and_measure(self):
        body = ("# X\n\nFirst claim with plenty of words so it counts as a real claim here.[^b]\n\n"
                "Second claim, also long enough to count as one of the page claims.[^a][^b]\n\n"
                "Third claim with enough words to count but carries no citation at all.\n\n"
                "[^a]: [[Src]]\n[^b]: [[Src]]\n[^z]: [[Unused]]\n")
        out, broken = L.normalize_citations(body)
        self.assertEqual(broken, [])
        self.assertIn("[^1]: [[Src]]", out)
        self.assertNotIn("[^2]:", out)                 # same target merged, unused dropped
        self.assertNotIn("Unused", out)
        cs = L.citation_stats(out, ["Src"])
        self.assertEqual((cs["claims"], cs["cited"]), (3, 2))
        self.assertEqual(L.drop_citations(out, ["Src"]).count("[^"), 0)

    def test_confidence_levels(self):
        m = {"type": "concept", "updated": L.today()}
        self.assertEqual(L.page_confidence({**m, "sources": ["a", "b", "c"]}, "x" * 300)[0], "high")
        self.assertEqual(L.page_confidence({**m, "sources": ["a", "b"]}, "x" * 300)[0], "medium")
        self.assertEqual(L.page_confidence({**m, "sources": ["a"]}, "x" * 300)[0], "low")
        self.assertEqual(L.page_confidence({**m, "sources": ["a", "b", "c"]}, "x" * 300, contradicted=True)[0], "medium")
        self.assertIsNone(L.page_confidence({"type": "source"}, "x")[0])

    def test_ingest_writes_footnotes_and_confidence(self):
        res = L.ingest(self.vault, self.src, quiet)
        _, body = self.vault.read_page(self.vault.find("Andrej Karpathy"))
        self.assertIn(f"[^1]: [[{res['source']}]]", body)
        self.assertNotIn("[^src]", body)
        cat = {json.loads(l)["title"]: json.loads(l) for l in (self.vault.wiki / "index.jsonl").read_text().splitlines()}
        self.assertEqual(cat["Andrej Karpathy"]["confidence"], "low")
        r = L.query(self.vault, "what is an llm wiki?", log=quiet)
        self.assertEqual(r["confidence"].get("LLM Wiki"), "low")
        prompt = self.srv.calls[-1]["body"]["messages"][-1]["content"]
        self.assertIn("(confidence: low", prompt)

    def test_lint_findings_report_and_undoable_fixes(self):
        res = L.ingest(self.vault, self.src, quiet)
        p = self.vault.find("Andrej Karpathy")
        meta, body = self.vault.read_page(p)
        meta["sources"] = list(meta.get("sources") or []) + ["Ghost Source"]
        meta["relations"] = [{"type": "defines", "to": "Nowhere Page"}]
        meta.pop("summary", None)
        p.write_text(L.dump_frontmatter(meta) + "\n" + body.replace("[^1]", "[^9]") + "\n", "utf8")
        before = p.read_text("utf8")
        r = L.lint(self.vault, log=quiet)
        checks = {(f["check"], f["fix"], f["severity"]) for f in r["findings"]}
        self.assertIn(("broken link", "AUTO", "warning"), checks)
        self.assertIn(("broken typed link", "AUTO", "error"), checks)
        self.assertIn(("unknown source", "AUTO", "warning"), checks)
        self.assertIn(("citations", "AUTO", "info"), checks)
        self.assertIn(("missing summary", "SUGGEST", "warning"), checks)
        self.assertIn(("low confidence", "REVIEW", "info"), checks)
        self.assertEqual(r["findings"][0]["severity"], "error")                 # sorted by severity
        js = json.loads((self.vault.root / ".wisewiki" / "lint.json").read_text())
        self.assertEqual(js["counts"], r["counts"])
        rep = (self.vault.wiki / "lint report.md").read_text()
        self.assertIn("## Errors (", rep); self.assertIn("**AUTO**", rep)
        self.assertEqual(p.read_text("utf8"), before)                           # lint alone changes nothing
        fx = L.apply_lint_fixes(self.vault, "auto", log=quiet)
        self.assertTrue(fx["run"])
        meta2, body2 = self.vault.read_page(p)
        self.assertNotIn("Ghost Source", meta2.get("sources"))
        self.assertFalse(meta2.get("relations"))
        self.assertIn("[^1]", body2)
        self.assertFalse(meta2.get("summary"))                                  # SUGGEST is not applied automatically
        self.assertTrue(self.vault.find("Not Yet Written"))
        sug = next(f for f in L.lint(self.vault, log=quiet)["findings"] if f["check"] == "missing summary" and f["page"] == "Andrej Karpathy")
        L.apply_lint_fixes(self.vault, [sug["id"]], log=quiet)
        self.assertTrue(self.vault.read_page(p)[0].get("summary"))
        L.undo_run(self.vault, fx["run"], force=True, log=quiet)
        self.assertIn("Ghost Source", self.vault.read_page(p)[0].get("sources"))
        self.assertFalse(self.vault.find("Not Yet Written"))


class Research(unittest.TestCase):
    """Step 4: research finds and saves sources (SearXNG, Brave, Tavily), checked by a before/after snapshot,
    metered, and never writes wiki pages."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": self.url + "/v1", "model": "fake",
                                   "searxng_url": self.url, "research_block": ["blocked.example"]})
        cfg = json.loads((self.vault.root / "wisewiki.json").read_text())
        cfg.update({"brave_url": self.url + "/res/v1/web/search", "tavily_url": self.url + "/tavily/search"})
        (self.vault.root / "wisewiki.json").write_text(json.dumps(cfg))

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def wiki_state(self):
        return {p.relative_to(self.vault.root).as_posix(): p.read_bytes() for p in self.vault.wiki.rglob("*.md")}

    def test_searxng_saves_checks_and_never_writes_pages(self):
        before = self.wiki_state()
        r = L.research(self.vault, "graph aware rag", n=5, log=quiet)
        self.assertTrue(r["ok"], r["checks"])
        self.assertEqual([s["title"] for s in r["saved"]], ["Graph RAG explained", "Knowledge graphs for LLMs"])
        whys = {s["title"]: s["why"] for s in r["skipped"] + r["failed"]}
        self.assertIn("block list", whys["Spam farm"])
        self.assertIn("too thin", whys["Thin page"])
        self.assertIn("404", whys["Gone page"])
        meta, _ = L.parse_frontmatter((self.vault.root / r["saved"][0]["path"]).read_text())
        self.assertEqual((meta["research_query"], meta["research_rank"], meta["research_provider"]), ("graph aware rag", "1", "searxng"))
        self.assertFalse(list((self.vault.raw / "web").glob("thin*")))        # thin snapshot removed
        self.assertEqual({k: v for k, v in self.wiki_state().items() if not k.endswith("log.md")},
                         {k: v for k, v in before.items() if not k.endswith("log.md")})   # only the log changed
        self.assertEqual({p.relative_to(self.vault.root).as_posix() for p in self.vault.pending_raws()} >= {s["path"] for s in r["saved"]}, True)
        rec = [x for x in L.Meter(self.vault).records() if x.get("op") == "research"]
        self.assertEqual((len(rec), rec[0]["usd"], rec[0]["cloud"]), (1, 0.0, False))
        self.assertTrue((self.vault.root / ".wisewiki" / "research" / f"{r['run']}.json").exists())
        again = L.research(self.vault, "graph aware rag", n=5, log=quiet)        # same results: already saved, nothing new
        self.assertEqual((len(again["saved"]), len(again["have"])), (0, 2))
        self.assertTrue(again["ok"])

    def test_brave_and_tavily_need_keys_and_are_metered(self):
        with self.assertRaises(ValueError):
            L.research(self.vault, "graph", provider="brave", log=quiet)
        L.save_secret(self.vault, "BRAVE_API_KEY", "brave-test-key")
        L.save_secret(self.vault, "TAVILY_API_KEY", "tvly-test")
        r = L.research(self.vault, "graph", n=1, provider="brave", log=quiet)
        self.assertEqual(len(r["saved"]), 1)
        brave = [c for c in self.srv.calls if c["path"].startswith("/res/v1/web/search")][-1]
        self.assertEqual(brave["headers"]["x-subscription-token"], "brave-test-key")
        r2 = L.research(self.vault, "knowledge graphs", n=2, provider="tavily", log=quiet)
        self.assertEqual(len(r2["saved"]), 1)                                    # graph-rag already saved by brave
        tav = [c for c in self.srv.calls if c["path"] == "/tavily/search"][-1]
        self.assertEqual((tav["headers"]["authorization"], tav["body"]["query"]), ("Bearer tvly-test", "knowledge graphs"))
        recs = {x["provider"]: x for x in L.Meter(self.vault).records() if x.get("op") == "research"}
        self.assertEqual((recs["brave"]["usd"], recs["tavily"]["usd"], recs["tavily"]["cloud"]), (0.005, 0.008, True))

    def test_search_failures_are_explained(self):
        L.save_config(self.vault, {"searxng_url": "http://127.0.0.1:9"})
        with self.assertRaises(ValueError) as e:
            L.research(self.vault, "anything", log=quiet)
        self.assertIn("is SearXNG running", str(e.exception))
        L.save_secret(self.vault, "BRAVE_API_KEY", "wrong")
        with self.assertRaises(ValueError) as e:
            L.research(self.vault, "anything", provider="brave", log=quiet)
        self.assertIn("HTTP 401", str(e.exception))
        failed = [x for x in L.Meter(self.vault).records() if x.get("op") == "research"]
        self.assertTrue(all(not x["ok"] and x["usd"] == 0 for x in failed))     # failed searches cost nothing

    def test_allow_list(self):
        L.save_config(self.vault, {"research_allow": "example.org, wikipedia.org"})
        r = L.research(self.vault, "graph", log=quiet)
        self.assertEqual(r["saved"], [])
        self.assertFalse(r["ok"])                                                # results, but nothing saved
        self.assertTrue(all("allow list" in s["why"] or "block list" in s["why"] for s in r["skipped"]))
        self.assertEqual(sum("allow list" in s["why"] for s in r["skipped"]), 4)


def _png(w=400, h=300, pad=6000, marker=b""):
    import struct
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"\x00" * pad + marker


class ImagesAndTimeline(unittest.TestCase):
    """Step 5: a vision model describes figures inside sources; dated events become a checked timeline."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.vault = L.init_vault(self.d / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": self.url + "/v1", "model": "fake", "ocr": "off"})
        L.add_provider(self.vault, "vision", "custom", {"base_url": self.url + "/v1", "model": "qwen-vl"})
        L.save_config(self.vault, {"vision_provider": "vision"})

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def describe_calls(self):
        return [c for c in self.srv.calls if "Describe this image" in json.dumps(c["body"])]

    def test_pptx_and_docx_figures_are_described_skipped_and_cached(self):
        slide = lambda body: f'<p:sld {P_NS}><p:cSld><p:spTree>{body}</p:spTree></p:cSld></p:sld>'
        sp = lambda txt: f'<p:sp><p:txBody><a:p><a:r><a:t>{txt}</a:t></a:r></a:p></p:txBody></p:sp>'
        pic = lambda rid: f'<p:pic><p:blipFill><a:blip r:embed="{rid}"/></p:blipFill></p:pic>'
        f = _zip(self.d / "deck.pptx", {
            "ppt/presentation.xml": f'<p:presentation {P_NS}><p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId3"/></p:sldIdLst></p:presentation>',
            "ppt/_rels/presentation.xml.rels": REL.format('<Relationship Id="rId2" Target="slides/slide1.xml"/><Relationship Id="rId3" Target="slides/slide2.xml"/>'),
            "ppt/slides/slide1.xml": slide(sp("Revenue") + pic("rId5") + pic("rId6") + pic("rId7")),
            "ppt/slides/_rels/slide1.xml.rels": REL.format('<Relationship Id="rId5" Target="../media/chart.png"/>'
                                                            '<Relationship Id="rId6" Target="../media/icon.png"/><Relationship Id="rId7" Target="../media/logo.png"/>'),
            "ppt/slides/slide2.xml": slide(sp("Again") + pic("rId5")),
            "ppt/slides/_rels/slide2.xml.rels": REL.format('<Relationship Id="rId5" Target="../media/chart.png"/>'),
            "ppt/media/chart.png": _png(), "ppt/media/icon.png": _png(32, 32, 100), "ppt/media/logo.png": _png(marker=b"DECORATIVE"),
        })
        text = L.read_source(f, self.vault, quiet)
        self.assertIn("> [!figure] Figure 1 (slide 1)\n> A bar chart titled Revenue by year", text)
        self.assertEqual(text.count("[!figure]"), 1)               # icon too small, logo decorative, chart repeated
        self.assertEqual(len(self.describe_calls()), 2)           # chart + logo (the icon never reaches the model)
        L.read_source(f, self.vault, quiet)
        self.assertEqual(len(self.describe_calls()), 2)           # cached by image hash
        rec = [r for r in L.Meter(self.vault).records() if r.get("op") == "describe"]
        self.assertEqual({r["provider"] for r in rec}, {"vision"})
        w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
        d = _zip(self.d / "doc.docx", {
            "word/document.xml": f'<w:document {w}><w:body><w:p><w:r><w:t>Before the chart.</w:t></w:r></w:p>'
                                 '<w:p><w:r><w:drawing><a:graphic><a:blip r:embed="rId9"/></a:graphic></w:drawing></w:r></w:p>'
                                 '<w:p><w:r><w:t>After the chart.</w:t></w:r></w:p></w:body></w:document>',
            "word/_rels/document.xml.rels": REL.format('<Relationship Id="rId9" Target="media/image1.png"/>'),
            "word/media/image1.png": _png(500, 300),
        })
        dt_ = L.read_source(d, self.vault, quiet)
        self.assertLess(dt_.index("Before the chart."), dt_.index("[!figure]"))
        self.assertLess(dt_.index("[!figure]"), dt_.index("After the chart."))

    def test_photo_without_ocr_and_private_cloud_guard(self):
        img = self.d / "whiteboard.png"
        img.write_bytes(_png())
        text = L.read_source(img, self.vault, quiet)
        self.assertTrue(text.startswith("> [!figure] Figure 1 (whiteboard.png)"))
        L.add_provider(self.vault, "cloudvision", "custom", {"base_url": self.url + "/v1", "model": "m", "cloud": True})
        L.save_secret(self.vault, "CLOUDVISION_API_KEY", "k")
        L.save_config(self.vault, {"vision_provider": "cloudvision"})
        img.write_bytes(_png(401))                                      # new image, so the cache can't answer
        with self.assertRaises(SystemExit):                              # private source: no cloud vision, and no OCR either
            L.read_source(img, self.vault, quiet, private=True)
        L.save_config(self.vault, {"describe_images": "off"})
        with self.assertRaises(SystemExit):
            L.read_source(img, self.vault, quiet)

    def test_event_dates(self):
        P = L.parse_event_date
        self.assertEqual(P("April 4, 2023")[0], "2023-04-04")
        self.assertEqual(P("4th April 2023")[0], "2023-04-04")
        self.assertEqual(P("Sept 2021")[0], "2021-09")
        self.assertEqual(P("2020/1/5")[0], "2020-01-05")
        self.assertEqual(P("1969")[0], "1969")
        self.assertIsNone(P("2023-02-30")[0])
        self.assertIsNone(P("2023-13")[0])
        self.assertIsNone(P("someday")[0])
        self.assertIsNone(P("9999")[0])
        body = "# X\n\nText.\n\n## Timeline\n- 2024: later\n- March 2023: earlier[^1]\n- 2023-02-31: bad\n\n## Sources\n- [[S]]\n\n[^1]: [[S]]\n"
        out, ev, dropped = L.normalize_timeline(body, "New Source")
        self.assertEqual([e["date"] for e in ev], ["2023-03", "2024"])
        self.assertEqual(ev[1]["sources"], ["New Source"])            # uncited event credited to the source being ingested
        self.assertEqual(dropped[0]["why"], "2023-02-31 is not a real date")
        self.assertEqual(L.normalize_timeline(out, "New Source")[0], out)     # idempotent
        self.assertIn("## Sources", out)

    def test_ingest_builds_checked_timelines(self):
        res = L.ingest(self.vault, self.vault.raw / "llm-wiki-pattern.md", quiet, topic="Notes")
        chk = {c["check"]: c for c in res["checks"]}["timeline dates are valid"]
        self.assertFalse(chk["ok"]); self.assertEqual(chk["level"], "warn")
        self.assertIn("2023-02-30 is not a real date", chk["detail"])
        _, body = self.vault.read_page(self.vault.find("LLM Wiki"))
        self.assertIn("## Timeline\n\n- 2021: an earlier milestone for LLM Wiki[^1]\n- 2023-04-04: LLM Wiki is described", body)
        tl = (self.vault.wiki / "timeline.md").read_text()
        self.assertIn("## 2021", tl); self.assertIn("- **2023-04-04** — LLM Wiki is described in the source — [[LLM Wiki]]", tl)
        hub = self.vault.read_page(self.vault.find("Notes"))[1]
        self.assertIn("## Timeline (6)", hub)
        cat = {json.loads(l)["title"]: json.loads(l) for l in (self.vault.wiki / "index.jsonl").read_text().splitlines()}
        self.assertEqual(cat["LLM Wiki"]["events"][1], {"date": "2023-04-04", "what": "LLM Wiki is described in the source",
                                                         "sources": [res["source"]]})
        self.assertNotIn("timeline", cat)                                    # a special page, not catalogued
        # hand edits: a fixable date is an AUTO fix, an impossible one is for review
        p = self.vault.find("Andrej Karpathy")
        meta, body = self.vault.read_page(p)
        body = body.replace("- 2021:", "- March 2022:").replace("## Timeline\n\n", "## Timeline\n\n- 2022-13-01: typo\n")
        p.write_text(L.dump_frontmatter(meta) + "\n" + body, "utf8")
        f = {(x["check"], x["fix"]) for x in L.lint(self.vault, log=quiet)["findings"] if x["page"] == "Andrej Karpathy"}
        self.assertIn(("timeline date", "AUTO"), f); self.assertIn(("timeline date", "REVIEW"), f)
        L.apply_lint_fixes(self.vault, "auto", log=quiet)
        body2 = self.vault.read_page(p)[1]
        self.assertIn("- 2022-03: an earlier milestone", body2)
        self.assertNotIn("2022-13-01", body2)


class DeepResearch(unittest.TestCase):
    """Step 4b: parallel angles in rounds, gap-driven follow-ups, budgets, stop, resume and optional compile."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": self.url + "/v1", "model": "fake", "searxng_url": self.url})

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def pages(self):
        return {p.name: p.read_bytes() for p in self.vault.wiki.rglob("*.md") if p.name != "log.md"}

    def test_rounds_angles_gaps_and_checks(self):
        before = self.pages()
        r = L.deep_research(self.vault, "gut microbiome", rounds=3, log=quiet)
        self.assertTrue(r["ok"], r["checks"])
        self.assertEqual(set(r["angles"]), {"academic", "technical", "applied", "news", "contrarian"})   # every angle represented
        self.assertEqual([x["n"] for x in r["rounds"]], [1, 2])
        self.assertEqual(r["rounds"][0]["gaps"], ["long-term effects (round 2)"])
        self.assertEqual(r["stop_reason"], "no new questions to search")          # round 3 only repeated an old query
        self.assertTrue(r["skipped"] and all(s["why"] == "off-topic for this research" for s in r["skipped"]))
        self.assertFalse(any("Cheap watches" in s["title"] for s in r["saved"]))
        meta, _ = L.parse_frontmatter((self.vault.root / r["saved"][-1]["path"]).read_text())
        self.assertEqual((meta["research_round"], meta["research_run"]), ("2", r["run"]))
        self.assertIn(meta["research_angle"], ("academic", "contrarian"))
        self.assertEqual(self.pages(), before)                                    # research never writes pages
        planner = [c for c in self.srv.calls if "You plan web research" in json.dumps(c["body"])]
        self.assertEqual(len(planner), 1)
        st = json.loads((self.vault.root / ".wisewiki" / "research" / f"{r['run']}.json").read_text())
        self.assertEqual((st["status"], len(st["saved"])), ("done", len(r["saved"])))
        deep = L.deep_research(self.vault, "gut microbiome", deep=True, rounds=1, log=quiet)
        self.assertTrue({"historical", "adjacent", "data"} & set(deep["angles"]))
        self.assertEqual(len(deep["saved"]), 8)                                   # --deep saves 8 per round

    def test_limits_cost_cap_stop_and_resume(self):
        r = L.deep_research(self.vault, "gut microbiome", rounds=5, max_sources=4, log=quiet)
        self.assertEqual((len(r["saved"]), r["stop_reason"]), (4, "reached 4 sources"))
        L.save_config(self.vault, {"search_prices": {"searxng": 0.01}})
        r = L.deep_research(self.vault, "gut microbiome diet", rounds=5, max_usd=0.05, log=quiet)
        self.assertTrue(r["stop_reason"].startswith("cost cap reached"), r["stop_reason"])
        self.assertEqual(len(r["rounds"]), 1)
        L.save_config(self.vault, {"search_prices": {"searxng": 0}})
        stop = threading.Event()
        def log(m):
            if "new source(s) ·" in str(m):
                stop.set()
        r = L.deep_research(self.vault, "gut microbiome sleep", rounds=4, log=log, stop=stop)
        self.assertEqual((r["stop_reason"], len(r["rounds"])), ("stopped by you", 1))
        class Crash(Exception):
            pass
        def crash(m):
            if "new source(s) ·" in str(m):
                raise Crash()
        with self.assertRaises(Crash):
            L.deep_research(self.vault, "gut microbiome mood", rounds=3, log=crash, run_id="deep-crash")
        st = json.loads((self.vault.root / ".wisewiki" / "research" / "deep-crash.json").read_text())
        self.assertEqual((st["status"], len(st["rounds"])), ("running", 1))
        r = L.deep_research(self.vault, None, resume="deep-crash", log=quiet)
        self.assertEqual([x["n"] for x in r["rounds"]], [1, 2])
        self.assertEqual(len(r["saved"]), len({s["path"] for s in r["saved"]}))   # nothing saved twice across the crash
        with self.assertRaises(ValueError):
            L.deep_research(self.vault, None, resume="deep-crash", log=quiet)        # already finished

    def test_compile_ingests_each_source_and_writes_a_synthesis(self):
        r = L.deep_research(self.vault, "gut microbiome", rounds=1, per_round=2, compile=True, file_topic="Microbiome", log=quiet)
        self.assertEqual(len(r["compiled"]), 2)
        self.assertTrue(all(c.get("run") and c.get("source") for c in r["compiled"]))   # each one a checked, undoable run
        self.assertTrue(r["synthesis"])
        meta, _ = self.vault.read_page(self.vault.find(r["synthesis"]))
        self.assertEqual((meta["type"], meta.get("topics")), ("analysis", ["Microbiome"]))
        self.assertTrue(self.vault.find("Microbiome"))                             # topic hub
        self.assertEqual(L.parse_duration("1h30m"), 5400)
        self.assertEqual(L.parse_duration("45"), 2700)
        with self.assertRaises(ValueError):
            L.parse_duration("soon")


class ThesisMode(unittest.TestCase):
    """Step 4c: test a claim — evidence for and against in rounds, the weaker side searched next, a verdict held to
    code's own tally of the evidence, and an undoable thesis page."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": self.url + "/v1", "model": "fake", "searxng_url": self.url})

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def test_verdict_is_held_to_the_evidence(self):
        bal = lambda s, o, n=5: {"relevant": n, "irrelevant": 0, "count": {}, "score": {"supports": s, "opposes": o, "mixed": 0}}
        self.assertEqual(L.check_verdict("supported", bal(9, 2))[0], "supported")
        self.assertEqual(L.check_verdict("supported", bal(5, 4)), ("partially supported", "the model said 'supported', but the weighted evidence is 5 for vs 4 against"))
        self.assertEqual(L.check_verdict("supported", bal(2, 6))[0], "mixed")
        self.assertEqual(L.check_verdict("contradicted", bal(6, 2))[0], "mixed")
        self.assertEqual(L.check_verdict("contradicted", bal(1, 6))[0], "contradicted")
        self.assertEqual(L.check_verdict("supported", bal(9, 0, n=2))[0], "insufficient evidence")
        self.assertEqual(L.check_verdict("probably true", bal(3, 3))[0], "mixed")

    def test_thesis_run_end_to_end(self):
        claim = "fiber improves the gut microbiome"
        r = L.deep_research(self.vault, claim, thesis=True, log=quiet)
        self.assertEqual(r["plan"]["falsification"], ["well-powered trials find no change"])
        self.assertEqual({e["angle"] for e in r["evidence"] if e["round"] == 1}, {"supporting", "opposing", "mechanistic", "meta", "adjacent"})
        self.assertTrue(all(e["angle"] == "opposing" for e in r["evidence"] if e["round"] == 2))     # round 2 chased the weaker side
        gap = [c for c in self.srv.calls if "testing the claim" in json.dumps(c["body"])][0]
        self.assertIn("The opposing side has less evidence", gap["body"]["messages"][-1]["content"])
        self.assertEqual((r["model_verdict"], r["verdict"]), ("supported", "mixed"))                   # code overrode the model
        self.assertIn("weighted evidence is", r["verdict_note"])
        meta, body = self.vault.read_page(self.vault.find(r["page"]))
        self.assertEqual((meta["type"], meta["verdict"], meta["thesis"]), ("analysis", "mixed", claim))
        self.assertIn("> [!verdict] Mixed", body)
        self.assertIn("*Checked by code:", body)
        self.assertEqual(body.count("[^") - body.count("]: ["), len([e for e in r["evidence"] if e["stance"] != "irrelevant"]))
        self.assertTrue(all(s["path"] in {p.relative_to(self.vault.root).as_posix() for p in self.vault.pending_raws()} for s in r["saved"]))
        L.undo_run(self.vault, r["page_run"], log=quiet)                                                # the page is one undoable run
        self.assertFalse(self.vault.find(r["page"]))


class Outputs(unittest.TestCase):
    """Step 5b: reports, study guides, glossaries, comparisons, slides and timelines built only from the wiki's pages,
    checked by code, filed into wiki/outputs/ as undoable runs, and flagged by lint when their pages change."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": self.url + "/v1", "model": "fake"})
        L.ingest(self.vault, self.vault.raw / "llm-wiki-pattern.md", quiet, topic="LLM notes")

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def test_report_is_checked_and_filed(self):
        r = L.make_output(self.vault, "report", "the LLM wiki pattern", log=quiet)
        c = {x["check"]: x for x in r["checks"]}
        self.assertIn("Ghost Page", c["every link points to an existing page"]["detail"])
        self.assertFalse(c["claims cite a page"]["ok"])
        self.assertEqual(r["stats"]["grounding"], 0.5)
        p = self.vault.find(r["title"])
        self.assertEqual(p.parent.name, "outputs")
        meta, body = self.vault.read_page(p)
        self.assertEqual((meta["type"], meta["output"], meta["grounding"]), ("output", "report", "0.5"))
        self.assertNotIn("[[Ghost Page]]", body)
        self.assertIn("## Built from", body)
        self.assertNotIn("LLM notes", meta["built_from"])                     # topic hubs are not evidence
        self.assertIn(f"[[{r['title']}]]", (self.vault.wiki / "index.md").read_text())
        L.undo_run(self.vault, r["run"], log=quiet)
        self.assertFalse(self.vault.find(r["title"]))

    def test_glossary_comparison_study_guide_slides_timeline(self):
        g = L.make_output(self.vault, "glossary", "LLM wikis", log=quiet)
        body = self.vault.read_page(self.vault.find(g["title"]))[1]
        self.assertLess(body.index("**alpha term**"), body.index("**Beta**"))
        self.assertLess(body.index("**Beta**"), body.index("**Zeta term**"))
        self.assertNotIn("Uncited term", body)
        self.assertEqual(body.lower().count("**alpha term**"), 1)
        cmp_ = L.make_output(self.vault, "compare", "LLM Wiki vs Andrej Karpathy", log=quiet)
        self.assertEqual(cmp_["pages"][:2], ["LLM Wiki", "Andrej Karpathy"])
        self.assertTrue({x["check"]: x for x in cmp_["checks"]}["the table has a column per item"]["ok"])
        self.assertTrue({x["check"]: x for x in cmp_["checks"]}["claims cite a page"]["ok"])   # header row is not a claim
        with self.assertRaises(ValueError):
            L.make_output(self.vault, "comparison", "LLM Wiki vs Nothing Like This", log=quiet)
        sg = L.make_output(self.vault, "study", "LLM wikis", log=quiet)
        self.assertEqual((sg["kind"], sg["stats"]["questions"]), ("study-guide", 6))
        self.assertEqual(sg["stats"]["grounding"], 1.0)                                         # questions are not claims
        s = L.make_output(self.vault, "slides", "LLM wikis", log=quiet)
        meta, deck = self.vault.read_page(self.vault.find(s["title"]))
        self.assertTrue(meta["marp"])
        parts = deck.split("\n---\n")
        self.assertTrue(parts[0].strip().startswith(f"# {s['title']}"))
        self.assertTrue(all(sum(1 for l in x.splitlines() if l.startswith("- ")) <= 6 for x in parts[:-1]))
        self.assertIn("## Overview (cont.)", deck)
        self.assertTrue(parts[-1].strip().startswith("## Sources"))
        calls = len(self.srv.calls)
        tl = L.make_output(self.vault, "timeline", "", topic="LLM notes", log=quiet)
        self.assertEqual(len(self.srv.calls), calls)                                             # code only: no model call
        self.assertIn("**2023-04-04**", self.vault.read_page(self.vault.find(tl["title"]))[1])
        self.assertIn(f"[[{tl['title']}]]", self.vault.read_page(self.vault.find("LLM notes"))[1])  # listed on the topic hub

    def test_stale_outputs_are_flagged_and_rebuilt(self):
        r = L.make_output(self.vault, "report", "the LLM wiki pattern", log=quiet)
        self.assertEqual(L.stale_outputs(self.vault), [])
        p = self.vault.find("LLM Wiki")
        p.write_text(p.read_text() + "\nAn edit made later.\n", "utf8")
        f = [x for x in L.lint(self.vault, log=quiet)["findings"] if x["check"] == "output out of date"]
        self.assertEqual((len(f), f[0]["page"], f[0]["fix"]), (1, r["title"], "REVIEW"))
        r2 = L.make_output(self.vault, None, rebuild=r["title"], log=quiet)
        self.assertEqual((r2["title"], r2["rebuilt"], r2["kind"]), (r["title"], True, "report"))
        self.assertEqual(L.stale_outputs(self.vault), [])
        with self.assertRaises(ValueError):
            L.make_output(self.vault, "poem", "anything", log=quiet)


class Step6(unittest.TestCase):
    """Step 6: inbox, hooks (opt-in, fingerprinted), archive, retract, and reports across notebooks."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        old = L.config.LIB_HOME
        L.config.LIB_HOME = self.home
        self.addCleanup(lambda: setattr(L.config, "LIB_HOME", old))
        self.lib = L.Library(self.home)
        self.main = self.lib.vault()
        L.init_vault(self.main.root)
        self.cfg(self.main)
        self.lib.save(self.lib.data())

    def cfg(self, v, **extra):
        c = json.loads((v.root / "wisewiki.json").read_text())
        c.update({"backend": "openai", "base_url": self.url + "/v1", "model": "fake", "profile": "local", **extra})
        (v.root / "wisewiki.json").write_text(json.dumps(c))

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def test_inbox_cleans_names_sets_aside_and_ingests(self):
        box = self.main.root / "inbox"
        box.mkdir()
        (box / "Résumé (Final) v2!!.md").write_text("# Notes\n\nAndrej Karpathy describes an LLM wiki that compiles sources.")
        shutil.copy(self.main.raw / "llm-wiki-pattern.md", box / "copy of pattern.md")
        (box / "drawing.xyz").write_text("?")
        (box / "Link.url").write_text(f"[InternetShortcut]\nURL={self.url}/page/graph-rag\n")
        (box / ".hidden.md").write_text("x")
        self.assertEqual(self.lib.listing()[0]["inbox"], 4)
        r = L.inbox_and_ingest(self.main, quiet, settle=0)
        b = r["inbox"]
        self.assertEqual([m["to"] for m in b["moved"]], [f"raw/inbox/{L.today()}/resume-final-v2.md"])
        self.assertEqual(b["duplicates"][0]["same_as"], "raw/llm-wiki-pattern.md")
        self.assertEqual(b["unsupported"][0]["file"], "drawing.xyz")
        self.assertEqual(len(b["urls"]), 1)
        self.assertEqual(sum(1 for x in r["sources"] if x.get("run")), 2)               # the file and the link, each its own run
        self.assertEqual(sorted(f.name for f in box.iterdir()), [".hidden.md", "_done", "_duplicates", "_unsupported"])
        self.assertEqual(L.clean_filename("Ünïcode NAME.PDF"), "unicode-name.pdf")

    def test_hooks_are_opt_in_fingerprinted_and_can_veto_or_convert(self):
        hooks = self.main.root / ".wisewiki" / "hooks"
        hooks.mkdir(parents=True)
        out = self.home / "hook-out.json"
        (hooks / "post-ingest.py").write_text(f"import json,sys\nopen({str(out)!r},'w').write(sys.stdin.read())\n")
        src = self.main.pending_raws()[0]
        msgs = []
        L.ingest(self.main, src, msgs.append)
        self.assertFalse(out.exists())                                                     # not enabled: never runs
        self.assertTrue(any("is not enabled" in str(m) for m in msgs))
        self.assertEqual(L.hooks_set(self.main, enable=True), ["post-ingest.py"])
        r = L.ingest(self.main, src, quiet)
        got = json.loads(out.read_text())
        self.assertEqual((got["event"], got["result"]["run"]), ("post-ingest", r["run"]))
        (hooks / "post-ingest.py").write_text((hooks / "post-ingest.py").read_text() + "# changed\n")
        out.unlink()
        L.ingest(self.main, src, quiet)
        self.assertFalse(out.exists())                                                     # changed after enabling: stops
        self.assertTrue(L.hooks_status(self.main)[0]["changed"])
        (hooks / "pre-ingest-guard.py").write_text("import sys,json\nd=json.load(sys.stdin)\n"
                                                   "if 'secret' in d['file']: sys.exit('no secrets please')\n"
                                                   "print(json.dumps({'text': 'Converted by hook: Karpathy and LLM wikis.'}))\n")
        L.hooks_set(self.main, ["pre-ingest-guard.py"], enable=True)
        (self.main.raw / "secret.md").write_text("# s\n\nprivate stuff here")
        with self.assertRaises(SystemExit) as e:
            L.ingest(self.main, self.main.raw / "secret.md", quiet)
        self.assertIn("no secrets please", str(e.exception))
        msgs = []
        L.ingest(self.main, src, msgs.append)
        self.assertTrue(any("text supplied by hook pre-ingest-guard.py" in str(m) for m in msgs))

    def test_archive_and_retract(self):
        ml = self.lib.vault(self.lib.create("ML", template=self.main))
        with self.assertRaises(ValueError):
            self.lib.archive("Main")                                                       # the active one
        self.lib.archive("ML")
        self.assertTrue(next(n for n in self.lib.listing() if n["name"] == "ML")["archived"])
        with self.assertRaises(ValueError):
            self.lib.use("ML")
        self.lib.archive("ML", on=False)
        self.lib.use("ML")
        # retract: one source's pages lose its citation; a page resting only on it goes; undo brings it all back
        r1 = L.ingest(self.main, self.main.pending_raws()[0], quiet)
        t2 = self.main.raw / "second.md"
        t2.write_text("# Second\n\nMore about Andrej Karpathy and the LLM Wiki pattern.")
        r2 = L.ingest(self.main, t2, quiet)
        self.main.write_page("Only First", "concept", f"# Only First\n\nRests on one source.[^1]\n\n[^1]: [[{r1['source']}]]\n",
                             {"sources": [r1["source"]]})
        before = {p.relative_to(self.main.root).as_posix(): p.read_bytes() for p in self.main.root.rglob("*.md")
                  if ".wisewiki" not in p.parts and p.name not in ("log.md", "index.md", "timeline.md", "overview.md")}
        plan = L.retract(self.main, r1["source"])
        self.assertFalse(plan["applied"])
        self.assertIn("Only First", plan["remove"])
        self.assertIn("LLM Wiki", plan["strip"])
        self.assertTrue(self.main.find(r1["source"]))                                     # dry run changed nothing
        res = L.retract(self.main, r1["source"], apply=True, log=quiet)
        self.assertFalse(self.main.find(r1["source"]) or self.main.find("Only First"))
        self.assertFalse((self.main.root / r1["raw"]).exists())
        meta, body = self.main.read_page(self.main.find("LLM Wiki"))
        self.assertNotIn(r1["source"], [str(s) for s in meta.get("sources") or []])
        self.assertNotIn(f"[[{r1['source']}]]", body)
        self.assertIn(r2["source"], [str(s) for s in meta.get("sources") or []])
        L.undo_run(self.main, res["run"], log=quiet)
        after = {p.relative_to(self.main.root).as_posix(): p.read_bytes() for p in self.main.root.rglob("*.md")
                 if ".wisewiki" not in p.parts and p.name not in ("log.md", "index.md", "timeline.md", "overview.md")}
        self.assertEqual({k: v for k, v in after.items() if "/topics/" not in k}, {k: v for k, v in before.items() if "/topics/" not in k})

    def test_clip_into_another_notebook(self):
        import socket, urllib.request
        other = self.lib.vault(self.lib.create("Recipes", template=self.main))
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        httpd = L.QuietHTTPServer(("127.0.0.1", port), L.make_handler(self.main, port, self.lib))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def call(path, body=None):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
            with op.open(req, timeout=10) as r:
                return json.loads(r.read())
        r = call("/api/clip", {"title": "Banana bread", "url": "https://example.org/banana", "markdown": "# Banana bread\n\n" + "Mash bananas. " * 40,
                               "topic": "Baking", "notebook": "Recipes", "ingest": True})
        self.assertEqual(r["notebook"], "recipes")
        self.assertTrue((other.root / r["path"]).exists())
        self.assertFalse((self.main.root / r["path"]).exists())                       # not in the open notebook
        for _ in range(100):
            if call("/api/job?id=" + r["job"])["status"] != "running":
                break
            time.sleep(0.1)
        self.assertIn("Baking", call("/api/topics?notebook=recipes"))
        self.assertNotIn("Baking", call("/api/topics"))
        self.assertEqual(self.lib.active(), "main")                                    # the open notebook did not change
        self.lib.archive("Recipes")
        with self.assertRaises(Exception):
            call("/api/clip", {"title": "x", "url": "https://example.org/x", "markdown": "# x\n\n" + "y " * 300, "notebook": "Recipes"})

    def test_report_across_notebooks(self):
        ml = self.lib.vault(self.lib.create("ML", template=self.main))
        health = self.lib.vault(self.lib.create("Health", template=self.main))
        self.cfg(health, profile="local")
        self.cfg(self.main, profile="hybrid")
        for v in (ml, health):
            shutil.copy(self.main.raw / "llm-wiki-pattern.md", v.raw / "p.md")
            L.ingest(v, v.raw / "p.md", quiet)
        msgs = []
        r = L.make_output(self.main, "report", "LLM wiki", from_notebooks="ML, Health", log=msgs.append)
        self.assertTrue(any("routing: local — the strictest" in str(m) for m in msgs))
        self.assertTrue(all(c.startswith(("nb:ml/", "nb:health/")) for c in r["pages"]))
        c = {x["check"]: x for x in r["checks"]}
        self.assertTrue(c["every link points to an existing page"]["detail"].startswith("1 unknown"))   # only Ghost Page
        self.assertTrue(c["draws on every notebook"]["ok"])
        meta, body = self.main.read_page(self.main.find(r["title"]))
        self.assertEqual(meta["from_notebooks"], ["ML", "Health"])
        self.assertIn("[[nb:ml/", body)
        self.assertEqual(L.resolve_ref(self.main, r["pages"][0])[0].notebook, "ml")
        self.assertFalse([x for x in L.lint(self.main, log=quiet)["findings"] if x["check"] == "broken link"])   # nb: links are not broken
        p = L.resolve_ref(self.main, r["pages"][-1])[1]
        p.write_text(p.read_text() + "\nchanged in another notebook\n")
        self.assertEqual([x[0] for x in L.stale_outputs(self.main)], [r["title"]])
        self.lib.archive("Health")
        with self.assertRaises(ValueError):
            L.make_output(self.main, "report", "x", from_notebooks="Health", log=quiet)


class Step7(unittest.TestCase):
    """Step 7: graph-aware retrieval, pages each answer read and cited, and an eval set with before/after scores."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": self.url + "/v1", "model": "fake"})
        v = self.vault
        v.write_page("Fermentation", "concept", "# Fermentation\n\nGut bacteria ferment dietary fiber in the colon. See [[Colon Anatomy]].\n",
                     {"summary": "How gut bacteria break down fiber", "relations": [{"type": "supports", "to": "Butyrate", "evidence": "produces it"}]})
        v.write_page("Butyrate", "concept", "# Butyrate\n\nA short molecule that feeds the cells lining the large intestine.\n",
                     {"summary": "A short-chain fatty acid"})
        v.write_page("Colon Anatomy", "concept", "# Colon Anatomy\n\nThe large intestine has several sections.\n", {"summary": "Parts of the colon"})
        v.write_page("Gut", "topic", "# Gut\n\n[[Fermentation]] [[Butyrate]] [[Colon Anatomy]] [[Sleep]]\n", {"topic": "Gut"})
        v.write_page("Sleep", "concept", "# Sleep\n\nRest at night.\n", {"summary": "Sleep"})
        v.rebuild_index()

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def test_graph_adds_typed_neighbours_first(self):
        q = "how do bacteria ferment dietary fiber"
        plain = L.keyword_hits(self.vault, q, n=4, graph=False)
        self.assertEqual(plain[0], "Fermentation")
        self.assertNotIn("Butyrate", plain)
        why = {}
        hits = L.keyword_hits(self.vault, q, n=4, explain=why)
        self.assertEqual(hits[0], "Fermentation")                                         # the search hit keeps its place
        self.assertIn("Butyrate", hits)
        self.assertLess(hits.index("Butyrate"), hits.index("Colon Anatomy"))              # a typed link beats a plain one
        self.assertEqual(why["Butyrate"], "supports ← [[Fermentation]]")
        self.assertNotIn("Sleep", hits)                                                    # topic hubs are not a bridge
        L.save_config(self.vault, {"graph_expand": False})
        self.assertNotIn("Butyrate", L.keyword_hits(self.vault, q, n=4))

    def test_answers_record_reads_and_citations(self):
        L.ingest(self.vault, self.vault.raw / "llm-wiki-pattern.md", quiet)
        r = L.query(self.vault, "what is an llm wiki?", log=quiet)
        self.assertEqual(set(r["cited"]), {"LLM Wiki", "Retrieval-Augmented Generation"})
        u = L.page_usage(self.vault)
        self.assertEqual((u["_answers"], u["LLM Wiki"]["cited"]), (1, 1))
        c = json.loads((self.vault.root / "wisewiki.json").read_text()); c["max_query_pages"] = 1
        (self.vault.root / "wisewiki.json").write_text(json.dumps(c))
        r2 = L.query(self.vault, "what is an llm wiki?", log=quiet)
        self.assertTrue(r2["cited_unread"])                                                # cited a page it was not given
        for i in range(10):
            L.record_page_usage(self.vault, f"q{i}", ["LLM Wiki"], ["LLM Wiki"])
        f = [x for x in L.lint(self.vault, log=quiet)["findings"] if x["check"] == "never used"]
        self.assertTrue(f and "[[Sleep]]" in f[0]["detail"] and "[[LLM Wiki]]" not in f[0]["detail"])
        self.assertIn("## Most used pages", (self.vault.wiki / "lint report.md").read_text())

    def test_eval_scores_and_compares_runs(self):
        with self.assertRaises(ValueError):
            L.run_eval(self.vault, log=quiet)
        with self.assertRaises(ValueError):
            L.eval_add(self.vault, "q", "No Such Page")
        L.eval_add(self.vault, "how do bacteria ferment dietary fiber", "Fermentation, Butyrate")
        L.eval_add(self.vault, "what feeds the cells lining the large intestine", ["Butyrate"])
        r1 = L.run_eval(self.vault, k=3, log=quiet)
        self.assertEqual((r1["metrics"]["hit"], r1["metrics"]["recall"]), (1.0, 1.0))
        self.assertIsNone(r1["previous"])
        L.save_config(self.vault, {"graph_expand": False})
        r2 = L.run_eval(self.vault, k=3, log=quiet)
        self.assertEqual(r2["delta"]["recall"], -0.25)                                     # Butyrate drops out of question 1
        self.assertFalse(r2["settings"]["graph_expand"])
        self.assertEqual(r2["previous"]["id"], r1["id"])
        r3 = L.run_eval(self.vault, k=3, answer=True, log=quiet)
        self.assertIn("read_recall", r3["metrics"])
        self.assertEqual(L.page_usage(self.vault)["_answers"], 0)                           # eval runs are not counted as usage


class Step8(unittest.TestCase):
    """Step 8: source revisions instead of overwrites, bulk import (git, sitemap, Wayback), read-only MCP server."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.vault = L.init_vault(self.d / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": self.url + "/v1", "model": "fake"})

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def test_reclip_and_refresh_keep_old_versions(self):
        clip = {"title": "Notes page", "url": "https://example.org/notes", "markdown": "# Notes\n\n" + "first version " * 50}
        f, upd = L.save_clip(self.vault, clip)
        L.save_clip(self.vault, clip)                                                          # same content: no revision
        self.assertEqual(L.revisions_of(self.vault, f), [])
        f2, upd = L.save_clip(self.vault, {**clip, "markdown": "# Notes\n\n" + "second version " * 50})
        self.assertEqual((f2, upd), (f, True))
        revs = L.revisions_of(self.vault, f)
        self.assertEqual(len(revs), 1)
        self.assertIn("first version", (self.vault.root / revs[0]["path"]).read_text())
        meta, _ = L.parse_frontmatter(f.read_text())
        self.assertEqual((meta["revision"], meta["supersedes"]), ("2", revs[0]["path"]))
        self.assertNotIn(revs[0]["path"], [p.relative_to(self.vault.root).as_posix() for p in self.vault.pending_raws()])
        # refresh from the web
        g = L.fetch_url(self.vault, self.url + "/page/changing", log=quiet)
        r = L.ingest(self.vault, g, quiet)
        self.assertEqual(L.refresh_source(self.vault, g.relative_to(self.vault.root).as_posix(), log=quiet)["status"], "unchanged")
        self.srv.version = 2
        rr = L.refresh_source(self.vault, g.relative_to(self.vault.root).as_posix(), log=quiet)
        self.assertEqual(rr["status"], "changed")
        self.assertIn("Version 2", g.read_text())
        self.assertIn("Version 1", (self.vault.root / rr["revision"]).read_text())
        self.assertFalse((self.vault.raw / "_incoming").exists())
        r2 = L.ingest(self.vault, g, quiet)
        self.assertEqual(r2["source"], r["source"])                                            # same path → same source page
        with self.assertRaises(ValueError):
            L.refresh_source(self.vault, "raw/llm-wiki-pattern.md", log=quiet)                 # no web address

    def test_import_git_folder(self):
        repo = self.d / "docs-repo"
        (repo / "docs").mkdir(parents=True)
        (repo / "docs" / "guide.md").write_text("# Install guide\n\nHow to install the tool, step by step.\n")
        (repo / "docs" / "notes.txt").write_text("plain notes about the tool")
        (repo / "README.md").write_text("# Readme\n")
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True,
                                        env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        git("init", "-q"); git("add", "."); git("commit", "-qm", "one")
        r = L.import_sources(self.vault, "git", str(repo), path="docs", log=quiet)
        self.assertTrue(r["ok"], r["checks"])
        self.assertEqual(sorted(s["path"] for s in r["saved"]), ["raw/git/docs-repo/docs/guide.md", "raw/git/docs-repo/docs/notes.txt"])
        meta, _ = L.parse_frontmatter((self.vault.root / "raw/git/docs-repo/docs/guide.md").read_text())
        self.assertEqual((meta["title"], meta["source_path"], len(meta["source_commit"])), ("Install guide", "docs/guide.md", 40))
        again = L.import_sources(self.vault, "git", str(repo), path="docs", log=quiet)
        self.assertEqual((len(again["saved"]), len(again["have"])), (0, 2))
        (repo / "docs" / "guide.md").write_text("# Install guide\n\nA new way to install it.\n")
        git("commit", "-qam", "two")
        third = L.import_sources(self.vault, "git", str(repo), path="docs", log=quiet)
        self.assertTrue(third["ok"], third["checks"])
        self.assertEqual(third["updated"], ["raw/git/docs-repo/docs/guide.md"])
        self.assertEqual(len(L.revisions_of(self.vault, "raw/git/docs-repo/docs/guide.md")), 1)

    def test_import_sitemap_and_wayback(self):
        r = L.import_sources(self.vault, "sitemap", self.url, match="/page/", log=quiet)
        self.assertTrue(r["ok"], r["checks"])
        self.assertEqual(len(r["saved"]), 3)                                                    # 2 posts + about-us; the thin page is skipped
        self.assertTrue(any("too thin" in s["why"] for s in r["skipped"]))
        r = L.import_sources(self.vault, "sitemap", self.url + "/sitemap.xml", match="post-", log=quiet)
        self.assertEqual((len(r["saved"]), len(r["have"])), (0, 2))
        L.save_config(self.vault, {})
        c = json.loads((self.vault.root / "wisewiki.json").read_text()); c["wayback_url"] = self.url
        (self.vault.root / "wisewiki.json").write_text(json.dumps(c))
        w = L.import_sources(self.vault, "wayback", "http://example.com/history", limit=2, log=quiet)
        self.assertEqual(len(w["saved"]), 2)
        stamps = sorted(L.parse_frontmatter((self.vault.root / s["path"]).read_text())[0]["archived_at"] for s in w["saved"])
        self.assertEqual(stamps, ["2019-01-01", "2024-03-01"])                                  # first and last version
        self.assertTrue((self.vault.root / ".wisewiki" / "imports" / f"{w['run']}.json").exists())

    def test_mcp_server_is_read_only_and_hides_private_pages(self):
        L.ingest(self.vault, self.vault.raw / "llm-wiki-pattern.md", quiet)
        self.vault.write_page("Secret Plan", "concept", "# Secret Plan\n\nAn LLM wiki for private notes.\n", {"private": True, "summary": "x"})
        before = {p: p.read_bytes() for p in self.vault.root.rglob("*") if p.is_file() and ".wisewiki" not in p.parts}
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_wiki", "arguments": {"query": "llm wiki"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_page", "arguments": {"title": "LLM Wiki"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "read_page", "arguments": {"title": "Secret Plan"}}},
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "ask_wiki", "arguments": {"question": "x"}}},
                {"jsonrpc": "2.0", "id": 7, "method": "nope"}]
        r = subprocess.run([sys.executable, str(SCRIPT), "--vault", str(self.vault.root), "mcp"],
                           input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True, timeout=60)
        out = {x["id"]: x for x in map(json.loads, r.stdout.splitlines())}
        self.assertEqual(sorted(out), [1, 2, 3, 4, 5, 6, 7])                                  # the notification got no reply
        self.assertEqual(out[1]["result"]["protocolVersion"], "2025-06-18")
        tools = {t_["name"]: t_ for t_ in out[2]["result"]["tools"]}
        self.assertNotIn("ask_wiki", tools)                                                      # only with --allow-ask
        self.assertTrue(all(t_["annotations"]["readOnlyHint"] for t_ in tools.values()))
        found = [x["title"] for x in json.loads(out[3]["result"]["content"][0]["text"])["results"]]
        self.assertIn("LLM Wiki", found)
        self.assertNotIn("Secret Plan", found)
        self.assertIn("# LLM Wiki", out[4]["result"]["content"][0]["text"])
        self.assertTrue(out[5]["result"]["isError"])
        self.assertTrue(out[6]["result"]["isError"])
        self.assertEqual(out[7]["error"]["code"], -32601)
        after = {p: p.read_bytes() for p in self.vault.root.rglob("*") if p.is_file() and ".wisewiki" not in p.parts}
        self.assertEqual(before, after)                                                          # nothing written
        srv = L.MCPWiki(self.vault, allow_ask=True, include_private=True)
        self.assertIn("Secret Plan", srv.call("read_page", {"title": "Secret Plan"}))
        self.assertIn("Pages read:", srv.call("ask_wiki", {"question": "what is an llm wiki?"}))


class SearchLimits(unittest.TestCase):
    """v0.21: paid search is metered, stopped by the daily and monthly budgets, and by per-provider limits
    (searches and dollars, per day and month), including inside deep research's parallel rounds."""

    def setUp(self):
        self.srv, self.url = fake_llm.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = L.init_vault(Path(self.tmp.name) / "vault")
        L.save_config(self.vault, {"backend": "openai", "base_url": self.url + "/v1", "model": "fake", "searxng_url": self.url})
        cfg = json.loads((self.vault.root / "wisewiki.json").read_text())
        cfg.update({"brave_url": self.url + "/res/v1/web/search", "tavily_url": self.url + "/tavily/search"})
        (self.vault.root / "wisewiki.json").write_text(json.dumps(cfg))
        L.save_secret(self.vault, "BRAVE_API_KEY", "brave-test-key")
        L.save_secret(self.vault, "TAVILY_API_KEY", "tvly-test")

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def brave_calls(self):
        return len([c for c in self.srv.calls if c["path"].startswith("/res/v1/web/search")])

    def test_monthly_search_count_limit_stops_that_provider_only(self):
        L.save_config(self.vault, {"budget": {"search": {"brave": {"monthly_searches": 2}}}})
        r1 = L.research(self.vault, "graph", n=1, provider="brave", log=quiet)
        self.assertEqual(r1["search_warn"], [])                                    # 50% is under the 80% warning
        r2 = L.research(self.vault, "knowledge graphs", n=1, provider="brave", log=quiet)
        self.assertIn("2 of 2 searches this month — reached", " ".join(r2["search_warn"]))
        with self.assertRaises(L.SearchLimitError) as e:
            L.research(self.vault, "rag", n=1, provider="brave", log=quiet)
        self.assertIn("search limit reached", str(e.exception))
        self.assertEqual(self.brave_calls(), 2)                                     # the third never left the machine
        L.research(self.vault, "rag", n=1, provider="tavily", log=quiet)             # other providers keep working
        st = L.search_usage(self.vault)["brave"]
        self.assertEqual((st["month"]["searches"], st["over"]), (2, True))
        self.assertAlmostEqual(st["month"]["usd"], 0.01)

    def test_daily_budget_and_dollar_limit(self):
        L.save_config(self.vault, {"budget": {"daily_usd": 0.004}})
        L.research(self.vault, "graph", n=1, provider="brave", log=quiet)           # $0.005 → the day is used up
        with self.assertRaises(L.SearchLimitError) as e:
            L.research(self.vault, "rag", n=1, provider="brave", log=quiet)
        self.assertIn("daily budget", str(e.exception))
        L.research(self.vault, "rag", n=1, log=quiet)                               # free SearXNG is never blocked by money
        L.save_config(self.vault, {"budget": {"search": {"tavily": {"monthly_usd": 0.02}}}})   # daily budget cleared
        L.research(self.vault, "graph", n=1, provider="tavily", log=quiet)
        L.research(self.vault, "knowledge graphs", n=1, provider="tavily", log=quiet)    # $0.016
        with self.assertRaises(L.SearchLimitError) as e:                                 # the next would be $0.024
            L.research(self.vault, "rag", n=1, provider="tavily", log=quiet)
        self.assertIn("$0.016 of $0.02 this month", str(e.exception))

    def test_deep_research_stops_at_the_limit_even_in_parallel(self):
        L.save_config(self.vault, {"budget": {"search": {"searxng": {"daily_searches": 3}}}})
        r = L.deep_research(self.vault, "gut microbiome", rounds=3, log=quiet)
        self.assertIn("search limit reached", r["stop_reason"])
        n = len([x for x in L.Meter(self.vault).records() if x.get("task") == "search" and x.get("ok")])
        self.assertEqual(n, 3)                                                      # 5 angles in parallel, only 3 ran
        self.assertTrue(r["search_warn"])

    def test_limits_are_cleaned_shared_and_set_from_the_cli(self):
        with self.assertRaises(ValueError):
            L.save_config(self.vault, {"budget": {"search": {"bing": {"monthly_searches": 5}}}})
        L.save_config(self.vault, {"budget": {"monthly_usd": 20, "search": {"brave": {"monthly_searches": "2000", "daily_usd": 0, "bogus": 1}}}})
        b = self.vault.config()["budget"]
        self.assertEqual(b["search"], {"brave": {"monthly_searches": 2000}})
        self.assertEqual(b["monthly_usd"], 20)
        out = subprocess.run([sys.executable, str(SCRIPT), "--vault", str(self.vault.root), "budget", "--search", "tavily",
                              "--monthly-usd", "5", "--daily-searches", "50"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        b = L.Vault(self.vault.root).config()["budget"]
        self.assertEqual(b["search"]["tavily"], {"monthly_usd": 5.0, "daily_searches": 50})
        self.assertEqual(b["search"]["brave"], {"monthly_searches": 2000})          # other providers' limits kept
        self.assertEqual(b["monthly_usd"], 20)
        self.assertIn("tavily", out.stdout)


class Rename(unittest.TestCase):
    """v0.22: the app is WiseWiki. Folders, settings, environment variables and hook scripts from LLM Wiki keep working."""

    def test_old_names_are_migrated_and_still_read(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "lib"
            nb = home / "notebooks" / "main"
            (nb / "raw").mkdir(parents=True); (nb / "wiki").mkdir()
            (home / "notebooks.json").write_text(json.dumps({"active": "main", "notebooks": {"main": {"name": "Main", "path": "notebooks/main"}}}))
            (nb / "llmwiki.json").write_text(json.dumps({"model": "old-model"}))
            (nb / ".llmwiki").mkdir(); (nb / ".llmwiki" / "eval.jsonl").write_text("")
            (home / ".llmwiki").mkdir(); (home / ".llmwiki" / "usage.jsonl").write_text(json.dumps({"ts": "2026-01-01T00:00:00", "usd": 1, "cloud": True}) + "\n")
            v = L.Vault(nb)
            self.assertEqual(v.config()["model"], "old-model")
            self.assertTrue((nb / "wisewiki.json").exists() and not (nb / "llmwiki.json").exists())
            self.assertTrue((nb / ".wisewiki" / "eval.jsonl").exists())
            L.Library(home)
            self.assertEqual(len(L.Meter(L.Vault(nb, library=L.Library(home))).records()), 1)    # usage history kept
            os.environ["LLMWIKI_MODEL"] = "from-old-env"
            try:
                self.assertEqual(v.config()["model"], "from-old-env")
                os.environ["WISEWIKI_MODEL"] = "from-new-env"
                self.assertEqual(v.config()["model"], "from-new-env")                     # the new name wins
            finally:
                os.environ.pop("LLMWIKI_MODEL", None); os.environ.pop("WISEWIKI_MODEL", None)

    def test_mcp_and_cli_use_the_new_name(self):
        with tempfile.TemporaryDirectory() as d:
            v = L.init_vault(Path(d) / "v")
            msg = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}) + "\n"
            out = subprocess.run([sys.executable, str(SCRIPT), "--vault", str(v.root), "mcp"], input=msg,
                                 capture_output=True, text=True, timeout=30)
            info = json.loads(out.stdout.splitlines()[0])["result"]["serverInfo"]
            self.assertEqual((info["name"], info["title"]), ("wisewiki", "WiseWiki"))
            self.assertTrue((v.root / "wisewiki.json").exists())


class Package(unittest.TestCase):
    """v0.23: WiseWiki is a package of layered modules with service objects; the old function API still works."""

    def test_modules_import_only_earlier_layers_at_top_level(self):
        import ast
        order = list(L.MODULES)
        for name in order:
            tree = ast.parse((Path(L.__file__).parent / f"{name}.py").read_text("utf8"))
            for node in tree.body:                                   # top level only; local imports may go anywhere
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    dep = (node.module or node.names[0].name).split(".")[0]
                    self.assertIn(dep, order, f"{name} imports unknown module {dep}")
                    self.assertLess(order.index(dep), order.index(name), f"{name} imports {dep}, which comes later")

    def test_services_hang_off_the_vault_and_match_the_function_api(self):
        with tempfile.TemporaryDirectory() as d:
            v = L.init_vault(Path(d) / "v")
            self.assertIsInstance(v.ingestor, L.Ingestor)
            self.assertIs(v.linter.vault, v)
            for attr, cls in (("answerer", "Answerer"), ("researcher", "Researcher"), ("topic_manager", "TopicManager"),
                              ("relations", "Relations"), ("outputs", "Outputs"), ("usage", "Usage"), ("settings", "Settings")):
                self.assertIsInstance(getattr(v, attr), getattr(L, cls))
                self.assertIsInstance(getattr(v, attr), L.VaultService)
            self.assertEqual(v.ingestor.list_runs(), L.list_runs(v))
            self.assertEqual(v.topic_manager.topics(), L.topics(v))
            v.settings.save_config({"graph_expand": False})
            self.assertIs(v.config()["graph_expand"], False)
            self.assertEqual(L.ingest.__module__, "wisewiki.ingestion")

    def test_runs_as_a_module_and_from_the_launcher(self):
        root = Path(L.__file__).resolve().parent.parent
        for cmd in ([sys.executable, "-m", "wisewiki", "--help"], [sys.executable, str(SCRIPT), "--help"]):
            out = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("serve", out.stdout)


if __name__ == "__main__":
    unittest.main()
