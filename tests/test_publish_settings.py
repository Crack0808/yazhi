"""在臨時目錄驗證各客戶的發布連線，無外部請求。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from serpwatch.config import Config, ConfigChangedError
from serpwatch.publish_settings import get_channel, save_channel


class ChannelTests(unittest.TestCase):
    url = "https://publish.example/private-path?key=private-query"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.file = root / "data" / "publish-settings.json"
        config = root / "clients.json"
        config.write_text(json.dumps({
            "settings": {"db": str(root / "data" / "site.db")},
            "clients": [{"id": key, "name": key} for key in ("first", "second")],
        }), encoding="utf-8")
        self.cfg = Config(config)

    def get(self, cid="first"):
        return get_channel(self.cfg, cid)

    def save(self, cid="first", **fields):
        save_channel(self.cfg, cid, {"rev": self.get(cid)["rev"], **fields})

    def test_private_and_scoped_to_client(self):
        first, second = self.get(), self.get("second")
        self.assertNotEqual(first["rev"], second["rev"])
        self.assertEqual([first[k] for k in ("endpoint", "token", "callback_base")], ["", "", ""])
        self.assertFalse(self.file.exists())
        self.save(endpoint=self.url, token="abc123+/=", callback_base="https://events.example/")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.cfg.changed_on_disk())
        self.assertEqual(self.get("second"), second)
        saved = self.get()
        self.assertNotEqual(saved["rev"], first["rev"])
        self.assertEqual(saved["callback_base"], "https://events.example")
        self.assertEqual(saved["endpoint"], self.url)
        self.assertEqual(saved["token"], "abc123+/=")
        self.save("second", rev=second["rev"], endpoint="http://localhost:9000/inbox")
        self.assertEqual(self.get(), saved)
        self.save(action="disconnect")
        self.assertEqual(self.get(), first)
        self.assertNotIn("private-query", self.file.read_text(encoding="utf-8"))
        self.assertEqual(self.get("second")["endpoint"], "http://localhost:9000/inbox")

    def test_change_token_or_clear_explicitly_on_origin_change(self):
        self.save(endpoint=self.url, token="private-token")
        self.save(endpoint="https://PUBLISH.example:443/another", token="")
        self.assertEqual(self.get()["token"], "private-token")
        for url in ["https://other.example", "https://publish.example:9001", "http://localhost:8080"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.save(endpoint=url)
        self.save(endpoint="https://other.example", token="other-token")
        self.assertEqual(self.get()["token"], "other-token")
        self.save(endpoint="http://localhost:8080", clear_token="1")
        self.assertEqual(self.get()["token"], "")
        self.save(endpoint="", callback_base="http://127.0.0.1:8765/")
        self.assertEqual(self.get()["endpoint"], "http://localhost:8080")
        self.assertEqual(self.get()["callback_base"], "http://127.0.0.1:8765")
        self.save(callback_base="")
        self.assertEqual(self.get()["callback_base"], "")

    def test_reject_bad_input_without_disclosing_values(self):
        for endpoint in ["", "http://external.example/private", "https://user:private@example.com",
                         "https://example.com#private", "https://example.com/\nprivate"]:
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError) as error:
                self.save(endpoint=endpoint)
            self.assertNotIn("private", str(error.exception))
        for base in ["http://external.example:8000", "http://localhost", "https://example.com/secret",
                     "https://example.com?token=private", "https://example.com#frag", "https://example.com?",
                     "https://user@example.com", "https://127.0.0.1:99999/"]:
            with self.subTest(base=base), self.assertRaises(ValueError) as error:
                self.save(endpoint=self.url, callback_base=base)
            self.assertNotIn("private", str(error.exception))
        for token in ["private\r\nX-Header: x", "private\n", "private\t", "private token", "敏感"]:
            with self.subTest(token=token), self.assertRaises(ValueError) as error:
                self.save(endpoint=self.url, token=token)
            self.assertNotIn("private", str(error.exception))
        self.assertFalse(self.file.exists())

    def test_missing_mismatched_and_stale_forms(self):
        with self.assertRaises(ValueError):
            self.get("missing")
        with self.assertRaises(ValueError):
            self.save(client="second", endpoint=self.url)
        with self.assertRaises(ConfigChangedError):
            save_channel(self.cfg, "first", {"endpoint": self.url})
        rev = self.get()["rev"]
        self.save(endpoint=self.url)
        original = self.file.read_bytes()
        for action in ("save", "disconnect"):
            with self.assertRaises(ConfigChangedError):
                self.save(action=action, rev=rev)
        with self.assertRaises(ConfigChangedError):
            self.save(rev=self.get("second")["rev"])
        self.assertEqual(self.file.read_bytes(), original)

    def test_failed_write_and_invalid_json_cannot_destroy_saved_data(self):
        self.save(endpoint=self.url)
        original = self.file.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.save(token="new")
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])
        self.file.write_text("private malformed contents", encoding="utf-8")
        with self.assertRaises(ValueError) as error:
            save_channel(self.cfg, "first", {"action": "disconnect"})
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(self.file.read_text(encoding="utf-8"), "private malformed contents")
