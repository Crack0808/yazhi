"""監控範圍、歷史快照、臨時查詢和案件同步的離線回歸測試。"""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from serpwatch import __main__ as cli
from serpwatch.analyze import analyze_client
from serpwatch.cases import Cases
from serpwatch.config import Config
from serpwatch.plan import Planner
from serpwatch.providers import SerpBlock, SerpPage, SerpResult
from serpwatch.store import Store


URL = "https://example.org/story"
OLD, ACTIVE = "舊詞", "品牌"


def negative(rank=2):
    return SerpPage([SerpResult(rank, URL, "品牌 負評", "")])


class ActiveKeywordTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        path = root / "clients.json"
        path.write_text(json.dumps({
            "settings": {"db": str(root / "db"), "report_dir": str(root / "reports")},
            "negative_terms": ["負評"],
            "clients": [{"id": "c", "name": "測試", "keywords": [OLD, ACTIVE]}],
        }), encoding="utf-8")
        self.cfg = Config(path)
        self.client = self.cfg.client("c")
        self.store = Store(root / "db")
        self.addCleanup(self.store.conn.close)
        self.cases = Cases(self.store)

    def save(self, kw, page):
        self.store.save_run("c", kw, page, "test", "2026-01-01T09:00:00")

    def sync(self):
        return self.cases.sync(self.store, self.cfg)

    def test_history_does_not_reactivate_keywords(self):
        self.save(OLD, negative())
        self.save(ACTIVE, SerpPage([]))
        self.client["keywords"] = [" ", ACTIVE, ACTIVE]
        self.assertEqual([a["keyword"] for a in analyze_client(self.store, self.cfg, self.client)], [ACTIVE])
        self.assertEqual(self.sync()["created"], 0)
        self.assertEqual(Planner(self.store, self.cfg).analyze(self.client)["ranks"], {ACTIVE: {}})
        self.assertEqual(len(self.store.runs("c", OLD, 10)), 1)

    def test_shared_url_only_uses_active_rank_and_blocks(self):
        page = negative(2)
        page.blocks.append(SerpBlock("top_stories", 1, "品牌 負評", URL))
        self.save(OLD, page)
        self.save(ACTIVE, negative(16))
        self.assertEqual(self.sync()["created"], 1)
        self.client["keywords"] = [ACTIVE]
        self.assertEqual(self.sync()["left_serp"], 0)
        [case] = self.cases.list()
        self.assertEqual((case["keywords"], case["blocks"]), ([ACTIVE], []))
        self.assertEqual((case["latest_rank"], case["best_rank"]), (16, 2))
        self.save(ACTIVE, SerpPage([]))
        self.assertEqual(self.sync()["left_serp"], 1)
        self.assertEqual(self.cases.get(case["id"])["keywords"], [ACTIVE])
        self.assertIn("前 30 名", self.cases.events(case["id"])[0]["text"])

    def test_empty_list_pauses_existing_case_and_reactivation_preserves_history(self):
        self.save(OLD, negative())
        self.sync()
        [case] = self.cases.list()
        self.cases.set_status(case["id"], "working")
        self.client["keywords"] = []
        self.assertEqual(self.sync()["left_serp"], 1)
        self.assertEqual(analyze_client(self.store, self.cfg, self.client), [])
        paused = self.cases.get(case["id"])
        self.assertEqual((paused["in_serp"], paused["keywords"], paused["latest_rank"]), (0, [], None))
        self.assertEqual(paused["status"], "working")
        events = self.cases.events(case["id"])
        self.assertIn("已停止監控", events[0]["text"])
        self.assertEqual(self.sync()["left_serp"], 0)
        self.assertEqual(self.cases.events(case["id"]), events)
        self.client["keywords"] = [OLD]
        self.assertEqual(self.sync()["returned"], 1)
        self.assertEqual(self.cases.get(case["id"])["latest_rank"], 2)

    def test_missing_snapshot_is_not_an_exit(self):
        self.save(ACTIVE, negative())
        self.sync()
        self.store.delete_client("c")
        self.assertEqual(self.sync()["left_serp"], 0)
        self.assertTrue(self.cases.list()[0]["in_serp"])

    def test_shared_case_loses_obsolete_rank_when_remaining_snapshot_missing(self):
        self.save(OLD, negative(2))
        self.save(ACTIVE, negative(16))
        self.sync()
        self.store.delete_client("c")
        self.client["keywords"] = [ACTIVE]
        self.assertEqual(self.sync()["left_serp"], 0)
        [case] = self.cases.list()
        self.assertEqual((case["keywords"], case["latest_rank"]), ([ACTIVE], None))
        self.assertEqual(len(self.cases.events(case["id"])), 1)

    def fetch(self, *args):
        self.cfg.save()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                patch.object(cli, "_store", return_value=self.store), patch.object(cli, "load_env"):
            cli.main(["--config", str(self.cfg.path), "fetch", *args])

    @patch.object(cli, "_notify")
    @patch.object(cli, "SerpApiProvider")
    def test_unmonitored_fetch_is_temporary(self, provider, notify):
        self.client["keywords"] = [ACTIVE]
        provider.return_value.name = "test"
        provider.return_value.search.return_value = negative()
        self.fetch("--keyword", OLD)
        self.assertEqual(self.store.keywords("c"), [OLD])
        self.assertEqual(analyze_client(self.store, self.cfg, self.client), [])
        self.assertEqual(self.cases.list(), [])
        notify.assert_not_called()

    @patch.object(cli, "_notify")
    @patch.object(cli, "SerpApiProvider")
    def test_only_successful_current_queries_generate_notifications(self, provider, notify):
        self.save(OLD, SerpPage([]))
        self.save(OLD, negative())
        provider.return_value.name = "test"
        provider.return_value.search.side_effect = [RuntimeError("失敗"), negative()]
        with self.assertRaises(SystemExit):
            self.fetch("--no-report")
        self.assertEqual([a["keyword"] for a in notify.call_args.args[2]], [ACTIVE])

    @patch.object(cli, "SerpApiProvider")
    def test_empty_configuration_skips_provider_and_updates_report(self, provider):
        self.save(OLD, negative())
        self.sync()
        self.client["keywords"] = []
        self.fetch()
        provider.assert_not_called()
        report = Path(self.cfg.settings["report_dir"]) / "c.html"
        self.assertNotIn(OLD, report.read_text(encoding="utf-8"))
        self.assertFalse(self.cases.list()[0]["in_serp"])
