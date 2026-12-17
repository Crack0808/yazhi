"""客戶與關鍵字設定的離線測試，只操作暫存設定檔。"""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from serpwatch.client_settings import parse_keywords, revision, save_client
from serpwatch.config import Config, ConfigChangedError


class ClientSettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "clients.json"
        data = {"settings": {"depth": 50}, "clients": [
            {"id": "first", "name": "品牌", "keywords": ["品牌", "品牌 評價"],
             "owned_domains": ["brand.example"], "labels": {"https://blog.example": "owned"},
             "task_owned_urls": ["https://blog.example"], "legal_name": "品牌有限公司"},
            {"id": "second", "name": "Other", "keywords": ["別的詞"]},
        ]}
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.cfg = Config(self.path)
        self.client = self.cfg.client("first")

    def apply(self, action, **fields):
        return save_client(self.cfg, {"action": action, "client": "first", "rev": revision(self.client), **fields})

    def test_paste(self):
        self.assertEqual(parse_keywords(" 品牌 \t品牌 評價\r\n品牌,Ａ，Ｂ、Ｃ\nＡ\n ,  \nA  B "),
                         ["品牌", "品牌 評價", "Ａ", "Ｂ", "Ｃ", "A  B"])

    def test_create_with_and_without_keywords(self):
        cid, _ = save_client(self.cfg, {"action": "create", "name": " 新客戶 "})
        self.assertRegex(cid, r"^client-[0-9a-f]+$")
        self.assertEqual(self.cfg.client(cid)["keywords"], [])
        cid, msg = save_client(self.cfg, {"action": "create", "new_id": "a_B-3", "name": "品牌二",
                                         "keywords": "品牌二\t品牌二 評價\n品牌二",
                                         "owned_domains": "https://brand.tw/\nfacebook.com/brand"})
        self.assertEqual(cid, "a_B-3")
        self.assertIn("2 個", msg)
        saved = Config(self.path)
        self.assertEqual(saved.data, self.cfg.data)
        self.assertEqual(saved.client(cid)["keywords"], ["品牌二", "品牌二 評價"])
        self.assertEqual(saved.client(cid)["owned_domains"], ["https://brand.tw/", "facebook.com/brand"])

    def test_rejects_bad_names_ids_and_domains(self):
        old = self.path.read_bytes()
        for cid in ["demo", "INDEX", "FiRsT", "../path", "a/b", "x.html", "-a", ".", "a" * 65]:
            with self.subTest(cid=cid), self.assertRaises(ValueError):
                save_client(self.cfg, {"action": "create", "name": "新客戶", "new_id": cid})
        for name in [" ", " other ", " 品牌"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                save_client(self.cfg, {"action": "create", "name": name})
        for domain in ["not a url", "file:///x", "https://", "https://user:pass@brand.tw"]:
            with self.subTest(domain=domain), self.assertRaises(ValueError):
                self.apply("edit", name="新名稱", owned_domains=domain)
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(Config(self.path).data, self.cfg.data)

    def test_edit_only_changes_profile(self):
        expected = deepcopy(self.cfg.data)
        expected["clients"][0].update(name="品牌新名稱", owned_domains=[])
        self.apply("edit", name="品牌新名稱", owned_domains="", new_id="change", keywords="忽略")
        self.assertEqual(expected, Config(self.path).data)
        self.assertEqual(self.client, expected["clients"][0])
        self.assertEqual(revision(self.client), revision(dict(reversed(list(self.client.items())))))

    def test_pause_resume_and_add(self):
        self.apply("pause", selected=json.dumps(["品牌 評價", "品牌 評價", "品牌"]))
        self.assertEqual(self.client["keywords"], [])
        self.assertEqual(self.client["paused_keywords"], ["品牌", "品牌 評價"])
        self.apply("resume", selected=json.dumps(["品牌 評價"]))
        _, msg = self.apply("add", keywords="品牌 評價\n品牌\n品牌 投訴\n品牌 投訴")
        for text in ("恢復 1 個", "新增 1 個", "略過已監控的 1 個"):
            self.assertIn(text, msg)
        self.assertEqual(self.client["keywords"], ["品牌 評價", "品牌", "品牌 投訴"])
        self.assertNotIn("paused_keywords", self.client)
        self.assertEqual(self.cfg.data, Config(self.path).data)
        with patch.object(self.cfg, "save") as save:
            self.apply("add", keywords="品牌")
            save.assert_not_called()

    def test_bad_selection_is_all_or_nothing(self):
        old = self.path.read_bytes()
        for value in [None, "品牌", [], ["品牌", "別的詞"], ["品牌", {}]]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.apply("pause", selected=json.dumps(value))
        with self.assertRaises(ValueError):
            self.apply("resume", selected=json.dumps(["品牌"]))
        with self.assertRaises(ValueError):
            self.apply("add", keywords="， \n")
        self.assertEqual(old, self.path.read_bytes())
        self.assertEqual(self.cfg.data, Config(self.path).data)

    def test_old_form_and_external_changes(self):
        old_rev = revision(self.client)
        self.apply("add", keywords="新詞")
        with self.assertRaises(ConfigChangedError):
            self.apply("edit", rev=old_rev, name="過期編輯")
        expected = deepcopy(self.cfg.data)
        other = Config(self.path)
        other.client("second")["name"] = "外部修改"
        other.save()
        with self.assertRaises(ConfigChangedError):
            self.apply("pause", selected=json.dumps(["新詞"]))
        self.assertEqual(self.cfg.data, expected)
        self.assertEqual(Config(self.path).data, other.data)

    def test_failed_write_keeps_memory_unchanged(self):
        expected = deepcopy(self.cfg.data)
        with patch.object(self.cfg, "save", side_effect=OSError):
            with self.assertRaises(OSError):
                self.apply("add", keywords="未寫入")
            with self.assertRaises(OSError):
                self.apply("create", name="未建立")
        self.assertEqual(self.cfg.data, expected)
        self.assertEqual(self.cfg.clients, expected["clients"])
        self.assertIs(self.client, self.cfg.client("first"))
