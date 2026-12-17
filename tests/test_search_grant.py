"""授權測試只用暫存目錄、虛構金鑰與模擬的帳戶回覆。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from serpwatch import search_grant as grant
from serpwatch.direct_http import APIError


KEY = "test-only-serpapi-" + "a" * 36
ENV = "test-only-environment-" + "b" * 36
ACCOUNT = {"account_id": "test-account-123", "api_key": KEY, "email": "test@example.invalid"}


class SearchGrantTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = SimpleNamespace(settings={"db": "local.db"}, resolve=lambda p: self.root / p)
        self.private = self.root / "publishing-private"
        self.path = self.private / "search-serpapi.json"
        self.request = self.stub("request")
        self.load = self.stub("load_env")
        self.env = self.stub("os")
        self.env.environ = {"SERPAPI_KEY": "  " + ENV + "  "}

    def stub(self, name):
        handle = patch.object(grant, name)
        self.addCleanup(handle.stop)
        return handle.start()

    def test_reject_tavily_and_malformed_locally_before_network_or_storage(self):
        for bad in ("tvly-abc", "  TVLY-" + KEY, "", "short", KEY + "\n", KEY + " ",
                    "x" * 257, KEY + "字", "https://example.org/" + KEY, None, {}):
            for action in (grant.verify, lambda value: grant.save(self.cfg, value)):
                with self.subTest(value=bad), self.assertRaises(ValueError) as caught:
                    action(bad)
                if isinstance(bad, str) and bad.strip().lower().startswith("tvly-"):
                    self.assertIn("Tavily", str(caught.exception))
                self.assertNotIn(KEY, str(caught.exception))
        self.request.assert_not_called()
        self.assertFalse(self.private.exists())

    def test_verify_only_checks_account_and_does_not_store(self):
        for response in (ACCOUNT, {"account_id": "a" * 24}):
            self.request.reset_mock()
            self.request.return_value = (response, {})
            self.assertIsNone(grant.verify(KEY))
            self.request.assert_called_once_with("GET", "https://serpapi.com/account.json",
                                                 params={"api_key": KEY}, timeout=15)
        self.assertFalse(self.private.exists())

    def test_invalid_account_or_mismatched_key_never_echoes_response(self):
        for data in (None, [], {}, {"api_key": KEY}, dict(ACCOUNT, account_id=1),
                     dict(ACCOUNT, account_id="   "), dict(ACCOUNT, api_key=ENV),
                     dict(ACCOUNT, api_key=None), dict(ACCOUNT, api_key="字"),
                     dict(ACCOUNT, error=KEY), dict(ACCOUNT, errors=[ENV])):
            self.request.return_value = data, {}
            with self.subTest(response=data), self.assertRaises(ValueError) as caught:
                grant.verify(KEY)
            for private in (KEY, ENV, ACCOUNT["email"]):
                self.assertNotIn(private, str(caught.exception))
        self.assertFalse(self.private.exists())

    def test_request_errors_redacted_and_previous_key_retained(self):
        grant.save(self.cfg, ENV)
        for error in (APIError(403, {"error": KEY}), TimeoutError(KEY),
                      RuntimeError("https://serpapi.com/account.json?api_key=" + KEY)):
            self.request.side_effect = error
            with self.assertRaises(ValueError) as caught:
                grant.verify(KEY)
            self.assertNotIn(KEY, str(caught.exception))
            self.assertNotIn("account.json", str(caught.exception))
            self.assertEqual(grant.key(self.cfg), ENV)

    def test_private_file_takes_precedence_until_removal(self):
        self.assertFalse(grant.stored(self.cfg))
        self.assertEqual(grant.key(self.cfg), ENV)
        self.load.assert_called_once_with()
        self.load.reset_mock()
        self.request.return_value = (ACCOUNT, {})
        grant.verify(KEY)
        grant.save(self.cfg, KEY)
        self.assertTrue(grant.stored(self.cfg))
        self.assertEqual(grant.key(self.cfg), KEY)
        self.load.assert_not_called()
        self.request.assert_called_once()
        self.assertEqual(json.loads(self.path.read_text()), {"api_key": KEY})
        if os.name == "posix":
            self.assertEqual(self.private.stat().st_mode & 0o777, 0o700)
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        grant.remove(self.cfg)
        grant.remove(self.cfg)
        self.assertFalse(grant.stored(self.cfg))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.env.environ["SERPAPI_KEY"], "  " + ENV + "  ")
        self.assertEqual(grant.key(self.cfg), ENV)
        self.load.assert_called_once_with()
        self.env.environ.clear()
        self.assertEqual(grant.key(self.cfg), "")

    def test_corrupt_grant_stops_fallback_and_remains_removable(self):
        self.private.mkdir()
        for text in ("{", "[]", "{}", '{"api_key": 2}', '{"api_key": "tvly-test"}'):
            self.path.write_text(text, encoding="utf-8")
            self.assertTrue(grant.stored(self.cfg))
            with self.assertRaises(ValueError):
                grant.key(self.cfg)
        self.load.assert_not_called()
        self.request.assert_not_called()
        grant.remove(self.cfg)
        self.assertEqual(grant.key(self.cfg), ENV)

    @unittest.skipUnless(os.name == "posix", "需使用 POSIX 符號連結")
    def test_never_read_or_remove_files_via_symlinked_directory(self):
        other = self.root / "other"
        other.mkdir()
        target = other / self.path.name
        target.write_text(json.dumps({"api_key": ENV}), encoding="utf-8")
        self.private.symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError):
            grant.key(self.cfg)
        with self.assertRaises(ValueError):
            grant.save(self.cfg, KEY)
        with self.assertRaises(ValueError):
            grant.remove(self.cfg)
        self.assertEqual(json.loads(target.read_text()), {"api_key": ENV})
        self.load.assert_not_called()
