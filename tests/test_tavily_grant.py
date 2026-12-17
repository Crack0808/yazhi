"""只在暫存目錄測試 Tavily 授權，所有回覆、環境變數與憑證均為模擬資料。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from serpwatch import tavily_grant as grant
from serpwatch.direct_http import APIError


KEY = "tvly-test-" + "a" * 32
ENV = "tvly-test-" + "b" * 32
OTHER = "serpapi-test-" + "c" * 32


class TavilyGrantTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = SimpleNamespace(settings={"db": "test.db"}, resolve=lambda p: self.root / p)
        self.private = self.root / "publishing-private"
        self.path = self.private / "search-tavily.json"
        self.request = self.stub("request")
        self.load = self.stub("load_env")
        self.env = self.stub("os")
        self.env.environ = {"TAVILY_API_KEY": " " + ENV + " ", "SERPAPI_KEY": OTHER}

    def stub(self, name):
        handle = patch.object(grant, name)
        self.addCleanup(handle.stop)
        return handle.start()

    def test_invalid_input_rejected_before_storage_or_network(self):
        for bad in (OTHER, "", "tvly-", KEY + "\n", KEY + " ", KEY + "字", "https://example.org/" + KEY,
                    "tvly-" + "x" * 252, None, {}):
            for action in (grant.validate, grant.verify, lambda v: grant.save(self.cfg, v)):
                with self.subTest(value=bad), self.assertRaises(ValueError) as caught:
                    action(bad)
                self.assertNotIn(KEY, str(caught.exception))
                self.assertNotIn(OTHER, str(caught.exception))
        self.request.assert_not_called()
        self.assertFalse(self.private.exists())

    def test_only_verifies_by_usage_with_bearer_token(self):
        for usage in (0, 150, 0.5):
            self.request.reset_mock()
            self.request.return_value = ({"key": {"usage": usage, "limit": None},
                                          "account": {"current_plan": "Test"}}, {})
            self.assertIsNone(grant.verify(KEY))
            self.request.assert_called_once_with("GET", "https://api.tavily.com/usage", token=KEY, timeout=15)
        self.assertFalse(self.private.exists())

    def test_rejects_invalid_usage_and_ambiguous_responses(self):
        for data in (None, [], {}, {"key": KEY}, {"key": {}}, {"key": {"usage": True}},
                     {"key": {"usage": -1}}, {"key": {"usage": float("nan")}},
                     {"key": {"usage": float("inf")}}, {"key": {"usage": KEY}},
                     {"key": {"usage": 0}, "error": KEY}, {"key": {"usage": 0}, "detail": {"error": KEY}}):
            self.request.return_value = data, {}
            with self.subTest(response=data), self.assertRaises(ValueError) as caught:
                grant.verify(KEY)
            self.assertNotIn(KEY, str(caught.exception))

    def test_failures_never_display_api_response_or_replace_previous_key(self):
        grant.save(self.cfg, ENV)
        for error in (APIError(401, {"error": KEY}), APIError(429, {"detail": KEY}),
                      APIError(500), TimeoutError(KEY), RuntimeError("Bearer " + KEY)):
            self.request.side_effect = error
            with self.assertRaises(ValueError) as caught:
                grant.verify(KEY)
            self.assertNotIn(KEY, str(caught.exception))
            self.assertEqual(grant.key(self.cfg), ENV)

    def test_local_key_precedence_and_isolation_from_serpapi(self):
        self.private.mkdir()
        sibling = self.private / "search-serpapi.json"
        sibling.write_text(json.dumps({"api_key": OTHER}))
        self.assertFalse(grant.stored(self.cfg))
        self.assertEqual(grant.key(self.cfg), ENV)
        self.load.reset_mock()
        grant.save(self.cfg, KEY)
        self.assertTrue(grant.stored(self.cfg))
        self.assertEqual(grant.key(self.cfg), KEY)
        self.load.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text()), {"api_key": KEY})
        if os.name == "posix":
            self.assertEqual(self.private.stat().st_mode & 0o777, 0o700)
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        grant.remove(self.cfg)
        grant.remove(self.cfg)
        self.assertFalse(grant.stored(self.cfg))
        self.assertEqual(json.loads(sibling.read_text()), {"api_key": OTHER})
        self.assertEqual(grant.key(self.cfg), ENV)
        del self.env.environ["TAVILY_API_KEY"]
        self.assertEqual(grant.key(self.cfg), "")
        self.env.environ["TAVILY_API_KEY"] = OTHER
        with self.assertRaises(ValueError):
            grant.key(self.cfg)
        self.request.assert_not_called()

    def test_corrupt_file_never_uses_environment_fallback(self):
        self.private.mkdir()
        for raw in ("{", "[]", "{}", json.dumps({"api_key": OTHER})):
            self.path.write_text(raw)
            self.assertTrue(grant.stored(self.cfg))
            with self.assertRaises(ValueError):
                grant.key(self.cfg)
        self.load.assert_not_called()
        grant.remove(self.cfg)
        self.assertEqual(grant.key(self.cfg), ENV)

    @unittest.skipUnless(os.name == "posix", "需使用 POSIX 符號連結")
    def test_does_not_follow_symlinked_storage(self):
        target = self.root / self.path.name
        target.write_text(json.dumps({"api_key": ENV}))
        self.private.mkdir()
        self.path.symlink_to(target)
        with self.assertRaises(ValueError):
            grant.key(self.cfg)
        grant.remove(self.cfg)
        self.private.rmdir()
        self.private.symlink_to(self.root, target_is_directory=True)
        for action in (grant.key, grant.remove, lambda cfg: grant.save(cfg, KEY)):
            with self.assertRaises(ValueError):
                action(self.cfg)
        self.assertEqual(json.loads(target.read_text()), {"api_key": ENV})
        self.load.assert_not_called()
