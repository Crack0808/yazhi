"""用獨立的 SQLite 測試追蹤、租約與排程，不啟動執行緒或連線。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from serpwatch import domain_watch
from serpwatch.domain_scan import parse_domains
from serpwatch.store import Store


def result(status="registered", expiry=""):
    return {"status": status, "detail": "測試紀錄", "expires_at": expiry}


class DomainWatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "watch.db"
        self.watch = self.open_watch()
        self.clock = self.stub("time")
        self.clock.time.return_value = 1800000000
        self.thread = self.stub("Thread")
        self.discover = self.stub("domain_feed.discover")
        self.discover.return_value = []
        self.lookup = self.stub("domain_scan.check_domain")
        self.lookup.return_value = result()
        self.settings = dict(terms="Guide，Travel、guide", suffix="priority", feed=True, daily=True)

    def open_watch(self):
        store = Store(self.db)
        self.addCleanup(store.conn.close)
        return domain_watch.Watch(store)

    def stub(self, name):
        mocked = patch("serpwatch.domain_watch." + name)
        self.addCleanup(mocked.stop)
        return mocked.start()

    def run_pending(self):
        """手動執行最後一個排入背景的工作，讓執行時機可控。"""
        kwargs = self.thread.call_args.kwargs
        kwargs["target"](*kwargs["args"])

    def rows(self, cid="a"):
        return {r["domain"]: r for r in self.watch.rows(cid)}

    def test_variants_are_only_added_on_request(self):
        self.assertEqual(domain_watch.watch_names("Example, example", True),
                         ["example.com", "example.tw", "example.com.tw"])
        self.assertEqual(domain_watch.watch_names("example.com.tw"), ["example.com.tw"])
        for bad in ["example.com", "name-", "-name", "site/anything", "one two three four five six seven eight nine ten eleven"]:
            with self.assertRaises(ValueError):
                domain_watch.watch_names(bad, True)

    def test_batch_checks_once_in_input_order_and_prioritizes_expiring_domains(self):
        names = parse_domains("A.COM, b.com、a.com.\nc.com d.com e.com")
        self.lookup.side_effect = [result(), result("expired", "2026-01-01T00:00:00+00:00"),
                                   result("pending_delete"), result("redemption"), result("not_found")]
        self.watch.start("a", names=names, background=False)
        self.assertEqual(self.lookup.call_args_list, [call(f"{c}.com") for c in "abcde"])
        self.assertEqual(self.clock.sleep.call_count, 4)
        rows = self.rows()
        self.assertEqual(list(rows), ["c.com", "d.com", "b.com", "e.com", "a.com"])
        self.assertTrue(all(r["pinned"] and r["checked"] == self.clock.time() for r in rows.values()))
        self.assertEqual(rows["b.com"]["expires_at"], "2026-01-01T00:00:00+00:00")
        self.assertFalse(self.watch.job("a")["busy"])
        self.discover.assert_not_called()

    def test_limits_and_bad_settings_roll_back_without_starting_job(self):
        self.watch.change("a", "pin", "kept.com")
        too_many = [f"domain{i}.com" for i in range(domain_watch.LIMIT)]
        for params in [dict(names=too_many), dict(names=[]),
                       dict(settings=dict(self.settings, suffix="invalid")),
                       dict(settings=dict(self.settings, terms="bad/term")),
                       dict(settings=dict(self.settings, terms=" ".join(str(i) for i in range(11))))]:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.watch.start("a", **params)
        self.assertEqual(list(self.rows()), ["kept.com"])
        self.assertFalse(self.watch.job("a")["daily"])
        self.thread.assert_not_called()
        self.lookup.assert_not_called()
        self.discover.assert_not_called()

    def test_refresh_replaces_only_unpinned_candidates_and_deduplicates_overlaps(self):
        self.watch.change("a", "pin", "guide.com")
        self.discover.side_effect = [["guide.com", "guide.tw", "old.com"], ["guide.com", "new.com"]]
        self.watch.start("a", settings=self.settings, background=False)
        self.discover.assert_called_once_with(["guide", "travel"], "priority", domain_watch.FEED_LIMIT)
        self.assertEqual(self.lookup.call_args_list, [call("guide.com"), call("guide.tw"), call("old.com")])
        self.assertFalse(self.rows()["guide.tw"]["pinned"])
        self.watch.change("a", "pin", "GUIDE.TW.")
        self.clock.time.return_value += 10
        self.lookup.reset_mock()
        self.watch.start("a", background=False)
        rows = self.rows()
        self.assertEqual(set(rows), {"guide.com", "guide.tw", "new.com"})
        self.assertTrue(rows["guide.tw"]["pinned"])
        self.assertEqual(rows["guide.tw"]["auction_at"], 0)
        self.assertTrue(rows["guide.com"]["pinned"])
        self.assertEqual(rows["guide.com"]["auction_at"], self.clock.time())
        self.assertFalse(rows["new.com"]["pinned"])
        self.assertEqual(self.lookup.call_count, 3)

    def test_manual_input_does_not_refresh_feed_or_change_scheduled_time(self):
        self.discover.return_value = ["guide.tw"]
        self.watch.start("a", settings=self.settings, background=False)
        previous = self.watch.job("a")
        self.clock.time.return_value += 90
        self.lookup.reset_mock()
        self.watch.start("a", names=["manual.com"], background=False)
        self.lookup.assert_called_once_with("manual.com")
        self.assertEqual(self.discover.call_count, 1)
        current = self.watch.job("a")
        for key in ("daily", "next_run", "terms", "suffix", "feed"):
            self.assertEqual(current[key], previous[key])
        self.assertEqual(set(self.rows()), {"manual.com", "guide.tw"})

    def test_tick_only_runs_when_due_and_stop_during_scan_remains_in_effect(self):
        self.watch.start("a", settings=self.settings, background=False)
        clients = [{"id": "a"}, {"id": "b"}]
        due = self.clock.time() + domain_watch.DAY
        self.assertEqual(self.watch.job("a")["next_run"], due)
        self.clock.time.return_value = due - 1
        self.watch.tick(clients)
        self.thread.assert_not_called()
        self.clock.time.return_value = due
        self.watch.tick(clients)
        self.watch.tick(clients)
        self.thread.return_value.start.assert_called_once()
        self.run_pending()
        self.assertEqual(self.watch.job("a")["next_run"], due + domain_watch.DAY)
        self.clock.time.return_value += domain_watch.DAY
        self.watch.tick(clients)
        self.watch.change("a", "stop")
        self.run_pending()
        self.assertFalse(self.watch.job("a")["daily"])
        self.assertEqual(self.watch.job("a")["next_run"], 0)
        self.clock.time.return_value += domain_watch.DAY
        self.watch.tick(clients)
        self.assertEqual(self.thread.call_count, 2)

    def test_concurrent_connections_share_lease_but_keep_clients_independent(self):
        other = self.open_watch()
        self.watch.start("a", names=["same.com"])
        self.assertTrue(other.job("a")["busy"])
        with self.assertRaises(ValueError):
            other.start("a", names=["extra.com"])
        for action in ("pin", "remove"):
            with self.assertRaises(ValueError):
                other.change("a", action, "same.com")
        other.start("b", names=["same.com"], background=False)
        self.assertEqual(self.rows("b")["same.com"]["status"], "registered")
        self.assertEqual(self.rows()["same.com"]["status"], "waiting")
        self.run_pending()
        other.change("b", "remove", "same.com")
        self.assertEqual(self.rows("b"), {})
        self.assertEqual(list(self.rows()), ["same.com"])
        self.assertEqual(self.rows()["same.com"]["status"], "registered")

    def test_stale_inflight_response_cannot_overwrite_new_lease_or_result(self):
        other = self.open_watch()

        def delayed_response(_):
            self.clock.time.return_value += domain_watch.LEASE + 1
            other.start("a", names=["late.com"])
            return result("expired")

        self.lookup.side_effect = delayed_response
        self.watch.start("a", names=["late.com"], background=False)
        self.assertTrue(other.job("a")["busy"])
        self.assertEqual(self.rows()["late.com"]["status"], "waiting")
        self.lookup.side_effect = None
        self.run_pending()
        self.assertFalse(other.job("a")["busy"])
        self.assertEqual(self.rows()["late.com"]["status"], "registered")

    def test_feed_failure_preserves_previous_candidates_and_rechecks_pins(self):
        self.watch.change("a", "pin", "manual.com")
        self.discover.side_effect = [["guide.tw"], ValueError("private")]
        self.watch.start("a", settings=self.settings, background=False)
        candidate = self.rows()["guide.tw"]
        self.lookup.reset_mock()
        self.clock.time.return_value += 100
        self.watch.start("a", background=False)
        self.lookup.assert_called_once_with("manual.com")
        self.assertEqual(self.rows()["guide.tw"], candidate)
        message = self.watch.job("a")["message"]
        self.assertIn("保留", message)
        self.assertNotIn("private", message)

    def test_failed_lookups_continue_but_rate_limit_stops_remaining_requests(self):
        self.lookup.side_effect = [result("error"), result("unsupported"), result("rate_limited")]
        self.watch.start("a", names=["a.com", "b.tw", "c.com", "d.com"], background=False)
        self.assertEqual(self.lookup.call_count, 3)
        self.assertEqual(self.rows()["c.com"]["status"], "rate_limited")
        self.assertEqual(self.rows()["d.com"]["status"], "waiting")
        job = self.watch.job("a")
        self.assertFalse(job["busy"])
        self.assertIn("無法確認 3", job["message"])
        self.assertIn("已停止", job["message"])

    def test_unexpected_exception_releases_lease_without_echoing_provider_message(self):
        self.lookup.side_effect = RuntimeError("private")
        self.watch.start("a", names=["guide.com"], background=False)
        job = self.watch.job("a")
        self.assertFalse(job["busy"])
        self.assertIn("中斷", job["message"])
        self.assertNotIn("private", job["message"])
