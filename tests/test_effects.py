"""發布後的監控只使用測試資料庫，不呼叫抓取服務。"""
from serpwatch.effects import render_effects
from serpwatch.plan import Planner
from test_core import Base, DAY1, DAY2, DAY3, KW, NEG


ARTICLE = ("https://media.example/articles/7", "新文章")
DAY4 = "2026-01-04T09:00:00"


class EffectsTests(Base):
    def setUp(self):
        super().setUp()
        self.planner = Planner(self.store, self.cfg)
        self.task = {"client_id": "t", "keyword": KW, "status": "live", "url": NEG[0]}
        self.record = {"state": "published", "updated_at": DAY2,
                       "result_url": "http://www.MEDIA.example/articles/7/#article"}

    def render(self):
        return render_effects(self.planner, self.task, self.record)

    def test_no_effects_for_unpublished_or_missing_receipt(self):
        self.record["state"] = "pending"
        self.assertEqual(self.render(), "")
        self.record.update(state="published", result_url="")
        self.assertEqual(self.render(), "")

    def test_only_customer_keyword_and_real_post_publication_runs_count(self):
        page = self.serp({1: ARTICLE})
        self.save(page, DAY1)
        self.save(page, DAY2)
        self.store.save_run("other", KW, page, "test", DAY3)
        self.store.save_run("t", "其他關鍵字", page, "test", DAY3)
        self.store.save_run("t", KW, page, "demo", DAY3)
        self.client["keywords"].append("其他關鍵字")
        html = self.render()
        self.assertIn("待首次抓取", html)
        self.assertIn("已抓取 0 / 1", html)
        self.assertNotIn("其他關鍵字", html)
        self.assertNotIn("第 1 名", html)

    def test_rank_by_receipt_url_and_before_after_negatives(self):
        self.save(self.serp({2: NEG, 3: ("https://b.example/", NEG[1]), 11: ("https://c.example/", NEG[1])}), DAY1)
        # 寫入順序與抓取時間不同，同一網址出現多次時取最佳排名。
        self.save(self.serp({3: ARTICLE, 6: ARTICLE, 9: NEG}), DAY4)
        self.save(self.serp({19: ARTICLE}), DAY3)
        before = self.store.conn.total_changes
        html = self.render()
        self.assertEqual(before, self.store.conn.total_changes)
        self.assertIn("第 19 名", html)
        self.assertIn("第 3 名", html)
        self.assertIn("上升 16 名", html)
        self.assertIn("2 → 1", html)
        self.assertIn("2026-01-04 09:00", html)
        self.assertNotIn("第 9 名", html)

    def test_unranked_then_newly_ranked_and_stable_timestamp_order(self):
        self.save(self.serp({1: (ARTICLE[0] + "?page=2", "其他頁面")}), DAY3)
        html = self.render()
        self.assertIn("待下次抓取", html)
        self.assertIn("未上榜</td>", html)
        self.assertIn("已抓取 1 / 1 個關鍵字，0 個上榜", html)
        self.assertIn("— → 0", html)
        self.save(self.serp({11: ARTICLE}), DAY3)
        self.assertIn("新上榜", self.render())

    def test_drop_and_exit(self):
        self.save(self.serp({1: ARTICLE}), DAY3)
        self.save(self.serp({5: ARTICLE}), DAY4)
        self.assertIn("下降 4 名", self.render())
        self.save(self.serp(), DAY4)
        self.assertIn("跌出榜單", self.render())

    def test_all_active_keywords_escaped_and_deduplicated(self):
        self.client["keywords"] = [KW, "  " + KW, "<品牌&評價>", "  "]
        self.client["paused_keywords"] = ["舊關鍵字"]
        self.task["keyword"] = ""
        self.save(self.serp({4: ARTICLE}), DAY3)
        self.store.save_run("t", "舊關鍵字", self.serp({1: ARTICLE}), "test", DAY4)
        html = self.render()
        self.assertIn("已抓取 1 / 2 個關鍵字，1 個上榜", html)
        self.assertIn("&lt;品牌&amp;評價&gt;", html)
        self.assertNotIn("<品牌&評價>", html)
        self.assertNotIn("舊關鍵字", html)

    def test_paused_or_missing_keyword_never_falls_back_to_other_keywords(self):
        self.client["keywords"] = ["其他詞"]
        self.client["paused_keywords"] = [KW]
        self.save(self.serp({4: ARTICLE}), DAY3)
        html = self.render()
        self.assertIn("未啟用監控", html)
        self.assertIn('/clients?client=t', html)
        self.assertNotIn("<table>", html)
        self.client["keywords"] = []
        self.task["keyword"] = ""
        self.assertIn("目前沒有啟用中的關鍵字", self.render())
        self.task["status"] = "dropped"
        self.assertIn("已停止追蹤排名", self.render())
