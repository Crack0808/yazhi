"""任務追蹤、人工標記優先順序與自動標記的回收。"""
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from serpwatch.__main__ import cmd_label
from serpwatch.classify import classify, normalize_url
from serpwatch.config import Config, LABELS
from serpwatch.plan import Planner
from test_core import Base, DAY1, KW

URL = "https://news.example/story"
ALIAS = "http://www.NEWS.example/story/"
OTHER = "https://news.example/new"


class TaskLabelTests(Base):
    def setUp(self):
        super().setUp()
        self.planner = Planner(self.store, self.cfg)
        self.ranks = {KW: {normalize_url(URL): 14, normalize_url(OTHER): 7}}

    def saved_client(self):
        return Config(self.cfg_path).client("t")

    def test_new_task_preserves_all_manual_labels_on_add_change_and_cancel(self):
        for label in LABELS:
            with self.subTest(label=label):
                self.client["labels"] = {ALIAS: label}
                self.cfg.save()
                task_id = self.planner.add(self.client, "new", "專訪", url=URL, ranks=self.ranks)
                self.assertEqual(self.planner.get(task_id)["start_rank"], 14)
                self.assertEqual(self.client["labels"], {ALIAS: label})
                self.planner.update(task_id, self.client, {"url": OTHER}, self.ranks)
                self.assertEqual(self.saved_client()["labels"], {ALIAS: label, OTHER: "owned"})
                self.assertEqual(self.planner.get(task_id)["start_rank"], 7)
                self.planner.update(task_id, self.client, {"url": URL}, self.ranks)
                self.planner.update(task_id, self.client, {"status": "dropped"}, self.ranks)
                self.assertEqual(self.saved_client()["labels"], {ALIAS: label})
                self.assertNotIn("task_owned_urls", self.saved_client())

    def test_boost_tracks_rank_without_claiming_third_party_page(self):
        self.save(self.serp({14: (URL, "測試品牌 榮獲創新獎")}), DAY1)
        task_id = self.planner.add(self.client, "boost", "強化專訪", url=URL, ranks=self.ranks)
        self.assertEqual(self.analysis()["results"][13]["label"], "positive")
        self.assertEqual(self.planner.get(task_id)["start_rank"], 14)
        self.planner.update(task_id, self.client, {"url": OTHER}, self.ranks)
        self.assertEqual(self.planner.get(task_id)["start_rank"], 7)
        self.assertEqual(self.saved_client()["labels"], {})

    def test_report_distinguishes_task_ownership_from_a_manual_label(self):
        self.planner.add(self.client, "new", "專訪", url=URL)
        result = {"url": ALIAS}
        self.assertEqual(classify(result, self.saved_client(), self.cfg)[:2], ("owned", "task"))
        with redirect_stdout(StringIO()):
            cmd_label(self.cfg, SimpleNamespace(client="t", url=ALIAS, label="owned"))
        self.assertEqual(classify(result, self.saved_client(), self.cfg)[:2], ("owned", "manual"))

    def test_equivalent_urls_share_label_until_last_new_task_stops(self):
        one = self.planner.add(self.client, "new", "專訪", url=URL, ranks=self.ranks)
        two = self.planner.add(self.client, "new", "專訪二", url=ALIAS, ranks=self.ranks)
        self.planner.add(self.client, "boost", "強化", url=URL, ranks=self.ranks)
        self.planner.update(one, self.client, {"url": ""}, self.ranks)
        self.assertEqual(self.saved_client()["labels"], {URL: "owned"})
        self.assertFalse(self.planner.get(one)["tracking"])
        self.assertIsNone(self.planner.get(one)["start_rank"])
        self.planner.update(two, self.client, {"status": "dropped"}, self.ranks)
        self.assertEqual(self.saved_client()["labels"], {})
        self.assertNotIn("task_owned_urls", self.saved_client())

    def test_stop_and_resume_recompute_rank_without_reset_on_cosmetic_changes(self):
        self.save(self.serp({14: (URL, "專訪")}), DAY1)
        task_id = self.planner.add(self.client, "new", "專訪", url=URL, ranks=self.ranks)
        ranks = {KW: {normalize_url(URL): 5}}
        self.planner.update(task_id, self.client, {"url": ALIAS}, ranks)
        self.assertEqual(self.planner.get(task_id)["start_rank"], 14)
        self.planner.update(task_id, self.client, {"status": "dropped"}, ranks)
        [task] = self.planner.analyze(self.client)["tasks"]
        self.assertFalse(task["tracking"])
        self.assertIsNone(task["start_rank"])
        self.assertIsNone(task["current_rank"])
        self.planner.update(task_id, self.client, {"status": "doing"}, ranks)
        self.assertEqual(self.planner.get(task_id)["start_rank"], 5)
        self.assertEqual(self.saved_client()["labels"], {ALIAS: "owned"})

    def test_cli_label_or_clear_takes_precedence_over_automatic_ownership(self):
        for label in ("negative", "owned", "clear"):
            with self.subTest(label=label):
                self.client["labels"] = {}
                self.cfg.save()
                task_id = self.planner.add(self.client, "new", "專訪", url=URL)
                self.assertEqual(self.saved_client()["task_owned_urls"], [URL])
                with redirect_stdout(StringIO()):
                    cmd_label(self.cfg, SimpleNamespace(client="t", url=ALIAS, label=label))
                self.assertNotIn("task_owned_urls", self.saved_client())
                self.planner.update(task_id, self.client, {"status": "dropped"}, self.ranks)
                expected = {} if label == "clear" else {ALIAS: label}
                self.assertEqual(self.saved_client()["labels"], expected)

    def test_failed_save_rolls_back_task_and_in_memory_label(self):
        task_id = self.planner.add(self.client, "new", "專訪", url=URL)
        with mock.patch.object(self.cfg, "save", side_effect=OSError("無法寫入")):
            with self.assertRaises(OSError):
                self.planner.update(task_id, self.client, {"url": OTHER}, self.ranks)
        self.assertEqual(self.planner.get(task_id)["url"], URL)
        self.assertEqual(self.client, self.saved_client())
        self.assertEqual(self.client["labels"], {URL: "owned"})
