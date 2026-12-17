"""核心功能測試：python3 -m unittest discover -s tests -v

全部離線執行，不會呼叫 SerpAPI，也不會動到正式的 data/ 與 clients.json。
"""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path
from unittest import mock

from serpwatch.analyze import analyze_client, analyze_keyword
from serpwatch.cases import Cases
from serpwatch.classify import classify
from serpwatch.config import ROOT, Config
from serpwatch.notify import build_message, send
from serpwatch.plan import Planner
from serpwatch.providers import DemoProvider, SerpApiProvider, SerpBlock, SerpPage, SerpResult
from serpwatch.report import write_client_report
from serpwatch.store import Store

KW = "測試品牌"
NEG = ("https://bad.example/1", "測試品牌 詐騙")
DAY1, DAY2, DAY3 = "2026-01-01T09:00:00", "2026-01-02T09:00:00", "2026-01-03T09:00:00"


def signed_in_handler(app):
    """既有業務測試模擬已登入的營運身分。登入測試直接使用正式 make_handler。"""
    from serpwatch.web import make_handler
    handler = make_handler(app)
    handler.auth.session = mock.Mock(return_value=dict(
        id=1, username="test-operator", role="operator", csrf="session-csrf", pending=False, revision=1))

    class OperatorHandler(handler):
        def do_POST(self):
            if "Origin" not in self.headers:
                self.headers["Origin"] = "http://" + self.headers["Host"]
            return super().do_POST()

    return OperatorHandler


class Base(unittest.TestCase):
    settings: dict = {}

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        data = json.loads((ROOT / "clients.example.json").read_text(encoding="utf-8"))
        data["settings"].update({"db": str(self.tmp / "t.db"), "report_dir": str(self.tmp / "reports"),
                                 "depth": 30, "target_rank": 10, **self.settings})
        data["clients"] = [{
            "id": "t", "name": KW, "keywords": [KW],
            "owned_domains": ["brand.example", "facebook.com/brandtw", "linkedin.com/company/brandtw", "youtube.com/@brandtw"],
            "labels": {},
        }]
        self.cfg_path = self.tmp / "clients.json"
        self.cfg_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.cfg = Config(self.cfg_path)
        self.client = self.cfg.client("t")
        self.store = Store(self.cfg.resolve(self.cfg.settings["db"]))

    def tearDown(self) -> None:
        self.store.conn.close()
        shutil.rmtree(self.tmp)

    def serp(self, items=None, n=30, blocks=()) -> SerpPage:
        """items: {名次: (網址, 標題)}，其餘位置填一般頁面。"""
        items = items or {}
        results = [SerpResult(r, *items.get(r, (f"https://filler.example/{r}", f"一般頁面 {r}")), "") for r in range(1, n + 1)]
        return SerpPage(results, [], list(blocks))

    def save(self, page: SerpPage, ts: str) -> None:
        self.store.save_run("t", KW, page, "test", ts)

    def analysis(self):
        return analyze_keyword(self.store, self.cfg, self.client, KW)


class ClassifyTests(Base):
    def lab(self, url, title=""):
        return classify({"url": url, "title": title, "snippet": ""}, self.client, self.cfg)[0]

    def test_owned_matches_subdomains_and_case(self):
        self.assertEqual(self.lab("https://tw.linkedin.com/company/brandtw"), "owned")
        self.assertEqual(self.lab("https://m.facebook.com/brandtw/"), "owned")
        self.assertEqual(self.lab("https://www.youtube.com/@BrandTW/videos"), "owned")
        self.assertEqual(self.lab("https://shop.brand.example/item/1"), "owned")

    def test_owned_does_not_overmatch(self):
        self.assertNotEqual(self.lab("https://www.facebook.com/brandtwfake"), "owned")
        self.assertNotEqual(self.lab("https://notbrand.example/"), "owned")
        self.assertNotEqual(self.lab("https://www.facebook.com/someoneelse"), "owned")

    def test_negative_terms(self):
        self.assertEqual(self.lab("https://x.example/1", "測試品牌 真的不推薦"), "negative")
        self.assertEqual(self.lab("https://x.example/2", "測試品牌 差評整理"), "negative")
        self.assertEqual(self.lab("https://x.example/3", "测试品牌 诈骗"), "negative")
        self.assertEqual(self.lab("https://x.example/4", "測試品牌 榮獲創新獎"), "positive")

    def test_no_false_positive_on_substring(self):
        self.assertNotEqual(self.lab("https://x.example/5", "測試品牌 打造燦爛未來"), "negative")

    def test_manual_label_wins(self):
        self.client["labels"]["https://bad.example/1"] = "neutral"
        self.assertEqual(self.lab(*NEG), "neutral")


class SerpApiTests(Base):
    def provider(self, pages, autocomplete=None):
        p = SerpApiProvider("k", {**self.cfg.settings, "autocomplete": autocomplete is not None})
        p._sleep = lambda s: None
        calls = []

        def fake_get(params):
            calls.append(params)
            if params["engine"] == "google_autocomplete":
                if isinstance(autocomplete, Exception):
                    raise autocomplete
                return autocomplete
            return pages[params["start"] // 10]

        p._get = fake_get
        return p, calls

    def test_pagination_dedupe_and_blocks(self):
        page0 = {
            "organic_results": [{"link": f"https://a.example/{i}", "title": f"a{i}"} for i in range(10)],
            "serpapi_pagination": {"next": "x"},
            "answer_box": {"title": "測試品牌", "snippet": "測試品牌 是詐騙集團？", "link": "https://qa.example/ab"},
            "top_stories": [{"title": "測試品牌 遭起訴", "link": "https://news.example/1", "source": {"name": "某報"}}],
            "discussions_and_forums": [{"title": "測試品牌 是詐騙嗎", "link": "https://forum.example/1", "source": "PTT"}],
            "related_questions": [{"question": "測試品牌 可靠嗎？", "link": "https://qa.example/1"}],
            "related_searches": [{"query": "測試品牌 評價"}, {"items": [{"name": "測試品牌 詐騙"}]}],
            "inline_videos": [{"title": "開箱", "link": "https://www.youtube.com/watch?v=1", "channel": "某人"}],
            "local_results": {"places": [{"title": "測試品牌門市", "rating": 2.8, "reviews": 120}]},
        }
        page1 = {"organic_results": [{"link": "https://a.example/9", "title": "重複"}]
                 + [{"link": f"https://b.example/{i}", "title": f"b{i}"} for i in range(4)]}
        p, calls = self.provider([page0, page1], {"suggestions": [{"value": "測試品牌 詐騙"}, {"value": "測試品牌 徵才"}]})
        page = p.search(KW)
        self.assertEqual([r.rank for r in page.results], list(range(1, 15)))
        self.assertEqual(sum(1 for c in calls if c["engine"] == "google"), 2)  # 沒有下一頁就停
        self.assertEqual({b.block for b in page.blocks}, {
            "answer_box", "top_stories", "discussions", "related_questions", "related_searches",
            "inline_videos", "local_results", "autocomplete"})
        self.assertEqual(next(b for b in page.blocks if b.block == "top_stories").snippet, "某報")
        self.assertEqual(next(b for b in page.blocks if b.block == "local_results").rating, 2.8)
        self.assertEqual([b.title for b in page.blocks if b.block == "related_searches"], ["測試品牌 評價", "測試品牌 詐騙"])

    def test_depth_controls_pages(self):
        pages = [{"organic_results": [{"link": f"https://p{n}.example/{i}", "title": "x"} for i in range(10)],
                  "serpapi_pagination": {"next": "x"}} for n in range(20)]
        p, calls = self.provider(pages)
        p.settings["depth"] = 200
        self.assertEqual(len(p.search(KW).results), 200)
        self.assertEqual(len(calls), 20)

    def test_no_results_returns_empty_page(self):
        p, _ = self.provider([{"error": "Google hasn't returned any results for this query."}])
        self.assertEqual(p.search(KW).results, [])

    def test_other_errors_raise(self):
        p, _ = self.provider([{"error": "Invalid API key."}])
        with self.assertRaises(RuntimeError):
            p.search(KW)

    def test_autocomplete_failure_does_not_lose_rankings(self):
        page0 = {"organic_results": [{"link": "https://a.example/1", "title": "a"}]}
        p, _ = self.provider([page0], RuntimeError("額度用完"))
        page = p.search(KW)
        self.assertEqual(len(page.results), 1)
        self.assertTrue(p.warnings)

    def test_retry_on_network_error(self):
        p = SerpApiProvider("k", self.cfg.settings)
        p._sleep = lambda s: None
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = b'{"organic_results": []}'
        with mock.patch("urllib.request.urlopen", side_effect=[urllib.error.URLError("斷線"), ok]) as m:
            self.assertEqual(p._get({"engine": "google"}), {"organic_results": []})
        self.assertEqual(m.call_count, 2)

    def test_gives_up_after_retries(self):
        p = SerpApiProvider("k", self.cfg.settings)
        p._sleep = lambda s: None
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("斷線")) as m:
            with self.assertRaises(RuntimeError):
                p._get({"engine": "google"})
        self.assertEqual(m.call_count, 3)


class AlertTests(Base):
    def levels(self):
        return [(a["level"], a["text"]) for a in self.analysis()["alerts"]]

    def test_first_run_has_no_alerts(self):
        self.save(self.serp({3: NEG}), DAY1)
        self.assertEqual(self.levels(), [])

    def test_new_negative_outside_target_is_early_warning(self):
        self.save(self.serp(), DAY1)
        self.save(self.serp({25: NEG}), DAY2)
        self.assertEqual(self.levels(), [("warning", "新的負面結果出現（尚未進入第一頁）")])

    def test_fast_rise_outside_target(self):
        self.save(self.serp({28: NEG}), DAY1)
        self.save(self.serp({15: NEG}), DAY2)
        self.assertEqual(self.levels(), [("warning", "負面結果快速上升，接近第一頁")])

    def test_small_move_outside_target_is_quiet(self):
        self.save(self.serp({28: NEG}), DAY1)
        self.save(self.serp({25: NEG}), DAY2)
        self.assertEqual(self.levels(), [])

    def test_enter_target_is_critical(self):
        self.save(self.serp({15: NEG}), DAY1)
        self.save(self.serp({8: NEG}), DAY2)
        self.assertEqual(self.levels(), [("critical", "負面結果進入第一頁")])

    def test_rise_within_target(self):
        self.save(self.serp({8: NEG}), DAY1)
        self.save(self.serp({3: NEG}), DAY2)
        self.assertEqual(self.levels(), [("serious", "負面結果排名上升")])

    def test_negative_leaves_target(self):
        self.save(self.serp({8: NEG}), DAY1)
        self.save(self.serp({14: NEG}), DAY2)
        self.assertEqual(self.levels(), [("good", "負面結果跌出第一頁")])

    def test_controlled_drops_out(self):
        own = ("https://brand.example/", "官網")
        self.save(self.serp({2: own}), DAY1)
        self.save(self.serp({12: own}), DAY2)
        self.assertEqual(self.levels(), [("warning", "可控結果跌出第一頁")])

    def test_block_and_autocomplete_negatives(self):
        self.save(self.serp(blocks=[SerpBlock("autocomplete", 1, "測試品牌 評價")]), DAY1)
        self.save(self.serp(blocks=[
            SerpBlock("top_stories", 1, "測試品牌 遭起訴", "https://news.example/1", "某報"),
            SerpBlock("autocomplete", 1, "測試品牌 詐騙"),
            SerpBlock("local_results", 1, "門市", "", "評分 2.8", 2.8),
        ]), DAY2)
        a = self.analysis()
        self.assertEqual(sorted(t for _, t in self.levels()),
                         sorted(["熱門新聞出現負面內容", "搜尋建議出現負面內容", "地圖商家出現負面內容"]))
        self.assertEqual(a["stats"]["neg_blocks"], 3)
        self.assertEqual(a["suggestions"][0]["text"], "測試品牌 詐騙")
        self.assertEqual(a["suggestions"][0]["label"], "negative")

    def test_block_negative_disappears(self):
        self.save(self.serp(blocks=[SerpBlock("top_stories", 1, "測試品牌 遭起訴", "https://news.example/1")]), DAY1)
        self.save(self.serp(), DAY2)
        self.assertEqual(self.levels(), [("good", "熱門新聞的負面內容已消失")])


class TargetTwoPagesTests(Base):
    settings = {"target_rank": 20, "depth": 50}

    def test_two_page_target(self):
        self.save(self.serp({25: NEG}, n=50), DAY1)
        self.save(self.serp({15: NEG}, n=50), DAY2)
        a = self.analysis()
        self.assertEqual([(x["level"], x["text"]) for x in a["alerts"]], [("critical", "負面結果進入前 2 頁")])
        self.assertEqual(a["stats"]["neg_in_target"], 1)
        self.assertEqual(Planner(self.store, self.cfg).analyze(self.client)["keywords"][0]["need"], 1)

    def test_target_larger_than_depth_is_rejected(self):
        data = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        data["settings"].update({"target_rank": 40, "depth": 30})
        self.cfg_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(SystemExit):
            Config(self.cfg_path)


class CaseTests(Base):
    def test_block_only_negative_creates_case_and_tracks_exit(self):
        cases = Cases(self.store)
        story = SerpBlock("top_stories", 1, "測試品牌 遭起訴", "https://news.example/1", "某報")
        self.save(self.serp(blocks=[story]), DAY1)
        self.assertEqual(cases.sync(self.store, self.cfg)["created"], 1)
        [case] = cases.list("t")
        self.assertIsNone(case["latest_rank"])
        self.assertTrue(case["in_serp"])
        self.assertEqual(case["blocks"], ["熱門新聞"])
        self.save(self.serp(), DAY2)
        self.assertEqual(cases.sync(self.store, self.cfg)["left_serp"], 1)
        self.assertIn("前 30 名", cases.events(case["id"])[0]["text"])
        self.save(self.serp({7: ("https://news.example/1", "測試品牌 遭起訴")}), DAY3)
        self.assertEqual(cases.sync(self.store, self.cfg)["returned"], 1)
        self.assertEqual(cases.get(case["id"])["latest_rank"], 7)

    def test_same_url_in_organic_and_block_is_one_case(self):
        cases = Cases(self.store)
        self.save(self.serp({4: NEG}, blocks=[SerpBlock("discussions", 1, NEG[1], NEG[0], "PTT")]), DAY1)
        cases.sync(self.store, self.cfg)
        [case] = cases.list("t")
        self.assertEqual(case["latest_rank"], 4)
        self.assertEqual(case["blocks"], ["討論和論壇"])


class PlanTests(Base):
    def test_gap_candidates_and_coverage(self):
        self.save(self.serp({
            3: ("https://www.youtube.com/watch?v=bad", "測試品牌 詐騙實錄"),
            5: NEG,
            6: ("https://tw.linkedin.com/company/brandtw", "測試品牌 | LinkedIn"),
            15: ("https://www.youtube.com/@brandtw", "測試品牌 - YouTube"),
            18: ("https://brand.example/news", "測試品牌 新聞"),
        }), DAY1)
        data = Planner(self.store, self.cfg).analyze(self.client)
        kw = data["keywords"][0]
        self.assertEqual((kw["need"], len(kw["candidates"]), kw["shortfall"]), (2, 2, 0))
        cov = {c["id"]: c for c in data["coverage"]}
        self.assertEqual(cov["linkedin"]["state"], "ranked")
        self.assertEqual((cov["youtube"]["state"], cov["youtube"]["own_best"]), ("ranked_out", 15))
        self.assertEqual(cov["facebook"]["state"], "account")
        self.assertEqual(cov["104"]["state"], "missing")

    def test_task_url_becomes_owned_and_is_tracked(self):
        url = "https://news2.example/story"
        self.save(self.serp({14: (url, "測試品牌 專訪")}), DAY1)
        planner = Planner(self.store, self.cfg)
        ranks = planner.analyze(self.client)["ranks"]
        task_id = planner.add(self.client, "new", "專訪", url=url, ranks=ranks)
        self.assertEqual(planner.get(task_id)["start_rank"], 14)
        self.assertEqual(Config(self.cfg_path).client("t")["labels"], {url: "owned"})
        text = self.cfg_path.read_text(encoding="utf-8")
        self.assertIn('"keywords": ["測試品牌"]', text)  # 存檔後設定檔維持好讀的格式
        self.save(self.serp({9: (url, "測試品牌 專訪")}), DAY2)
        task = next(t for t in planner.analyze(self.client)["tasks"] if t["id"] == task_id)
        self.assertEqual(task["current_rank"], 9)


class ReportAndDemoTests(Base):
    settings = {"depth": 50, "target_rank": 20}

    def test_demo_respects_depth_and_report_renders(self):
        for d in range(5):
            self.save(DemoProvider(self.client, d, 5, depth=50).search(KW), f"2026-01-0{d + 1}T09:00:00")
        analyses = analyze_client(self.store, self.cfg, self.client)
        self.assertEqual(len(analyses[0]["results"]), 50)
        levels = {a["level"] for a in analyses[0]["alerts"]}
        self.assertTrue({"critical", "serious", "warning"} <= levels)
        html = write_client_report(self.client, analyses, self.tmp / "reports").read_text(encoding="utf-8")
        for text in ("前 2 頁", "熱門新聞", "搜尋建議", "建議加入監控的關鍵字", "顯示第 31"):
            self.assertIn(text, html)


class NotifyTests(Base):
    def test_message_and_payloads(self):
        self.save(self.serp(), DAY1)
        self.save(self.serp({5: NEG}), DAY2)
        analyses = analyze_client(self.store, self.cfg, self.client)
        text = build_message(self.client, analyses, ["critical"], "reports/t.html")
        self.assertIn("負面結果進入第一頁", text)
        self.assertIsNone(build_message(self.client, analyses, ["good"]))
        for fmt, key in (("slack", "text"), ("discord", "content"), ("json", "alerts")):
            with mock.patch("urllib.request.urlopen") as m:
                send("https://hooks.example/x", fmt, text, [])
            self.assertIn(key, json.loads(m.call_args[0][0].data))


class WebTests(Base):
    def test_pages_and_cross_site_block(self):
        from serpwatch.web import App

        for d in range(3):
            self.save(DemoProvider(self.client, d, 3).search(KW), f"2026-01-0{d + 1}T09:00:00")
        app = App(self.cfg)
        app.cases.sync(self.store, self.cfg)
        server = HTTPServer(("127.0.0.1", 0), signed_in_handler(app))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            for path in ("/", "/plan?client=t", "/case/1"):
                with urllib.request.urlopen(base + path) as resp:
                    self.assertEqual(resp.status, 200, path)
            req = urllib.request.Request(base + "/sync", data=b"", method="POST", headers={"Origin": "https://evil.example"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req)
            self.assertEqual(ctx.exception.code, 403)
            with urllib.request.urlopen(urllib.request.Request(base + "/sync", data=b"", method="POST")) as resp:
                self.assertIn("同步完成", resp.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
