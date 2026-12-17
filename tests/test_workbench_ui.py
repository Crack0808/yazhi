"""用暫存監控資料檢查案件清單、排行走勢及缺少資料時的提示。"""
from serpwatch.cases import Cases
from serpwatch.classify import normalize_url
from serpwatch.web_cases import _history, case_index
from test_core import Base, DAY1, DAY2, DAY3, KW, NEG


class WorkbenchTests(Base):
    def setUp(self):
        super().setUp()
        self.cases = Cases(self.store)

    def test_daily_trend_uses_final_run_and_best_active_keyword(self):
        self.client["keywords"].append("第二個詞")
        self.save(self.serp({1: NEG}), DAY1)
        self.save(self.serp({8: NEG}), DAY1.replace("09:", "12:"))
        self.store.save_run("t", "第二個詞", self.serp({6: NEG}), "test", DAY1)
        self.save(self.serp({4: NEG}), DAY3)
        self.store.save_run("t", "停用詞", self.serp({2: NEG}), "test", DAY2)
        self.cases.sync(self.store, self.cfg)
        latest, trends = _history(self.store, [self.client], self.cases.list())
        self.assertEqual(latest, DAY3)
        self.assertEqual(trends["t", normalize_url(NEG[0])], [None] * 11 + [6, None, 4])
        page = case_index(self.store, self.cfg, self.cases, {})
        self.assertIn("6、—、4", page)
        chart = page.split('class="spark"', 1)[1].split("</svg>", 1)[0]
        self.assertEqual(chart.count("<circle "), 2)

    def test_single_day_after_long_gap_is_not_a_new_case(self):
        self.save(self.serp({3: NEG}), DAY1)
        self.cases.sync(self.store, self.cfg)
        self.save(self.serp({5: NEG}), "2026-01-15T09:00:00")
        self.cases.sync(self.store, self.cfg)
        page = case_index(self.store, self.cfg, self.cases, {})
        self.assertIn("單日紀錄", page)
        self.assertNotIn('class="spark"', page)

    def test_empty_and_one_result(self):
        page = case_index(self.store, self.cfg, self.cases, {})
        self.assertIn("尚無監控資料", page)
        self.assertIn("尚無案件", page)
        self.save(self.serp({2: (NEG[0], NEG[1] + " <品牌>")}), DAY1)
        self.cases.sync(self.store, self.cfg)
        page = case_index(self.store, self.cfg, self.cases, {})
        self.assertIn("&lt;品牌&gt;", page)
        self.assertIn(f'data-keywords="{KW}"', page)
        self.assertIn('data-rank="2"', page)
