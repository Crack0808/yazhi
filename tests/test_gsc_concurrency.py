"""在暫存工作台暫停模擬的 Google 回覆，同時變更站點或文章。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from serpwatch.domain_watch import DAY
from serpwatch.web import App
from test_core import Base
from test_domain_content import ARTICLE, GOOGLE, PASSWORD, PROP, RECEIPT, SITE, USER, revision, site_fields, target


class InspectionConcurrencyTests(Base):
    def setUp(self):
        super().setUp()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.content = self.app.content
        self.stub("domain_wp.verify_site", "編輯部")
        self.publish = self.stub("domain_wp.publish_post", RECEIPT)
        self.verify = self.stub("domain_gsc.verify", GOOGLE)
        self.stub("domain_gsc.submit", None)
        self.google = self.stub("domain_gsc.inspect", {"status": "indexed", "detail": "已建立索引"})
        self.connect()
        self.content.save("t", {**ARTICLE, **target(self.site)}, True)
        self.aid = self.content.articles("t")[0]["id"]

    def stub(self, name, result):
        mock = patch("serpwatch.domain_content." + name, autospec=True, return_value=result)
        self.addCleanup(mock.stop)
        return mock.start()

    def connect(self):
        self.content.connect("t", dict(site=SITE, username=USER, password=PASSWORD))
        self.site = self.content.sites("t")[0]
        self.change("link_gsc", prop=PROP)

    def change(self, action, **fields):
        self.content.configure("t", {**site_fields(self.site), **fields}, action)
        self.site = self.content.site("t", self.site["id"])

    def article(self):
        return self.content.article("t", self.aid)

    @contextmanager
    def inspecting(self, manual=False):
        started, resume = Event(), Event()

        def delayed(grant, url):
            started.set()
            self.assertTrue(resume.wait(5))
            return self.google.return_value

        self.google.side_effect = delayed
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = (worker.submit(self.content.inspect, "t", self.aid) if manual
                      else worker.submit(self.content.tick))
            try:
                self.assertTrue(started.wait(5))
                yield future
            finally:
                resume.set()
                self.google.side_effect = None
                future.result(timeout=5)
        self.assertFalse(self.content.checking)

    def test_sitemap_change_keeps_valid_result(self):
        with self.inspecting():
            self.change("sitemap", sitemap=SITE + "/wp-sitemap.xml")
        item = self.article()
        self.assertEqual((item["inspection"], item["coverage"]), ("indexed", "已建立索引"))
        self.assertEqual(item["next_check"], item["inspected"] + DAY)
        self.content.tick()
        self.google.assert_called_once_with(GOOGLE, RECEIPT["url"])

    def test_unlink_preserves_history_and_skips_remaining_queued_articles(self):
        self.content.inspect("t", self.aid)
        self.change("link_gsc", prop=PROP)  # 讓有歷史紀錄的文章再次排入檢查
        self.publish.return_value = {"post_id": 43, "url": SITE + "/another/"}
        self.content.save("t", {**ARTICLE, **target(self.site), "nonce": "b" * 32}, True)
        before = self.content.articles("t")
        self.google.reset_mock()
        self.google.return_value = {"status": "excluded", "detail": "舊授權的結果"}
        with self.inspecting():
            self.change("unlink_gsc")
        self.google.assert_called_once_with(GOOGLE, RECEIPT["url"])
        self.assertEqual(self.article()["coverage"], "已建立索引")
        self.assertEqual(self.article()["next_check"], 0)
        self.assertEqual(self.content.articles("t"), [dict(a, prop="") for a in before])

    def test_rotated_key_same_property_rechecks_without_delay(self):
        before = self.article()
        with self.inspecting():
            self.verify.return_value = dict(GOOGLE, private_key="replacement")
            self.change("link_gsc", prop=PROP)
        self.assertEqual(self.article(), before)
        self.content.tick()
        self.google.assert_called_with(self.verify.return_value, RECEIPT["url"])
        self.assertEqual(self.article()["inspection"], "indexed")

    def test_reconnected_site_same_google_grant_ignores_previous_result(self):
        before = self.article()
        with self.inspecting():
            self.change("disconnect")
            self.connect()
        self.assertEqual(self.article(), before)

    def test_manual_inspection_reports_skipped_result_after_republish(self):
        with self.inspecting(manual=True) as future:
            form = {**ARTICLE, **target(self.site), **revision(self.article()), "title": "新版"}
            self.content.save("t", form, True)
        message = parse_qs(urlsplit(future.result()).query)["msg"][0]
        self.assertIn("已略過", message)
        self.assertEqual((self.article()["inspection"], self.article()["next_check"]), ("", 0))
