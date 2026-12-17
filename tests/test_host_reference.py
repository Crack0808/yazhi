"""以精簡的 Majestic Million CSV 驗證本機查詢與更新，測試不連網。"""
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from serpwatch import host_reference as ref


HEADER = b"GlobalRank,TldRank,Domain,TLD,RefSubNets,RefIPs\n"
ROWS = b"1,1,example.org,org,600,800\n2,1,site.com,com,300,360\n"


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.cfg = SimpleNamespace(settings={"db": "test.db"}, resolve=lambda db: self.path / db)
        self.db = self.path / "test.db"
        self.db.write_bytes(b"unchanged")
        count = patch.object(ref, "_COUNT", 2)
        count.start()
        self.addCleanup(count.stop)
        https = patch("http.client.HTTPSConnection")
        self.https = https.start()
        self.addCleanup(https.stop)
        self.conn = self.https.return_value

    def reply(self, data=HEADER + ROWS, status=200, size=None):
        response = io.BytesIO(data)
        response.status = status
        response.getheader = lambda key: str(len(data) if size is None else size)
        self.conn.getresponse.return_value = response
        return response

    def read(self):
        return ref.lookup(self.cfg, ["site.com", "EXAMPLE.ORG", "pages.example.org", "org", "' OR 1=1 --"])

    def test_fixed_source_atomic_local_index_exact_match(self):
        self.assertEqual(self.read(), {"updated": "", "ranks": {}})
        self.https.assert_not_called()
        self.reply()
        when = ref.update(self.cfg)
        datetime.fromisoformat(when)
        self.assertEqual(self.read(), {"updated": when, "ranks": {
            "example.org": {"rank": 1, "subnets": 600}, "site.com": {"rank": 2, "subnets": 300}}})
        self.assertEqual(ref.lookup(self.cfg, []), {"updated": when, "ranks": {}})
        self.https.assert_called_once_with("downloads.majestic.com", timeout=20)
        self.conn.request.assert_called_once_with("GET", "/majestic_million.csv",
                                                 headers={"User-Agent": "SerpWatch/1.0", "Accept": "text/csv"})
        self.assertEqual(self.db.read_bytes(), b"unchanged")

    def test_bad_data_or_network_failures_leave_previous_cache_intact(self):
        self.reply()
        ref.update(self.cfg)
        previous = self.read()
        for data in [b"", b"<html>", HEADER, HEADER + ROWS[:27], HEADER + ROWS * 2,
                     HEADER + ROWS.replace(b"2,1", b"3,1"), HEADER + ROWS.replace(b"300", b"601"),
                     HEADER + ROWS.replace(b"300", b"0"), HEADER + ROWS.replace(b"300", b"invalid"),
                     HEADER + ROWS.replace(b"site.com", b"example.org"),
                     HEADER + ROWS.replace(b"site.com", b"site.com/path"), HEADER + b"x" * 2050]:
            with self.subTest(data=data[:60]):
                self.reply(data)
                with self.assertRaisesRegex(ValueError, "Majestic Million"):
                    ref.update(self.cfg)
                self.assertEqual(self.read(), previous)
        self.conn.request.side_effect = TimeoutError("private")
        with self.assertRaises(ValueError) as caught:
            ref.update(self.cfg)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(self.read(), previous)
        self.assertEqual(set(self.path.iterdir()), {self.db, ref._cache(self.cfg)})

    def test_redirect_limits_and_timeout(self):
        for options in [{"status": 302}, {"status": 429}, {"size": ref._MAX_BYTES + 1},
                        {"size": len(HEADER + ROWS) + 10}, {"size": "x"}]:
            self.reply(**options)
            with self.assertRaises(ValueError):
                ref.update(self.cfg)
        self.reply()
        with patch.object(ref.time, "monotonic", side_effect=[0, 130]), self.assertRaises(ValueError):
            ref.update(self.cfg)
        self.assertEqual(self.conn.request.call_count, 6)
        self.assertEqual(self.read(), {"updated": "", "ranks": {}})

    def test_concurrent_reader_sees_only_a_complete_version(self):
        self.reply()
        ref.update(self.cfg)
        before = self.read()
        actual_replace = ref.os.replace

        def replace(src, dest):
            self.assertEqual(self.read(), before)
            actual_replace(src, dest)

        self.reply(HEADER + ROWS.replace(b"300", b"299"))
        with patch.object(ref.os, "replace", side_effect=replace):
            ref.update(self.cfg)
        self.assertEqual(self.read()["ranks"]["site.com"]["subnets"], 299)

    def test_unreadable_cache_is_optional(self):
        cache = ref._cache(self.cfg)
        cache.write_bytes(b"bad data")
        self.assertEqual(self.read(), {"updated": "", "ranks": {}})
        cache.unlink()
        cache.symlink_to(self.db)
        self.assertEqual(self.read(), {"updated": "", "ranks": {}})
        self.https.assert_not_called()
