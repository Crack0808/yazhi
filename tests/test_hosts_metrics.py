"""以暫存 SQLite 與合成搜尋快照驗證建頁平台的辨識、篩選與排名。"""
from datetime import datetime, timedelta

from serpwatch.hosts import SERVICES, match_service, report, selection
from serpwatch.providers import SerpBlock, SerpPage, SerpResult
from test_core import Base, KW


NOW = datetime(2026, 12, 16, 15, 12, 30)
SECOND = "另一個監控詞"
SITES = "https://sites.google.com/view/sample/about"
BLOG = "https://sample.blogspot.com/2026/01/news.html"
WP = "https://sample.wordpress.com/"


class HostMetricsTests(Base):
    def snapshot(self, when, items=(), *, keyword=KW, cid="t", provider="test", blocks=()):
        page = SerpPage([SerpResult(rank, url, "一般標題", "") for rank, url in items],
                        blocks=list(blocks))
        self.store.save_run(cid, keyword, page, provider, when.isoformat())

    def summary(self, keyword="", days=7):
        return report(self.store, self.cfg, self.client, keyword, days, now=NOW)

    def test_public_page_formats(self):
        examples = {
            "sites": [SITES, "HTTPS://SITES.GOOGLE.COM:443/view/社團?lang=zh#view",
                      "https://sites.google.com/view/%E7%A4%BE%E5%9C%98"],
            "blogger": [BLOG, "http://SAMPLE.blogspot.com:80/"],
            "wordpress": [WP, "https://my-blog.wordpress.com/關於我/"],
            "notion": ["https://my-workspace.notion.site/info-123"],
            "wix": ["https://brand.wixsite.com/our-site/about"],
            "wixstudio": ["https://brand.wixstudio.io/our-site"],
            "canva": ["https://brand.my.canva.site/", "https://my.canva.site/portfolio"],
            "carrd": ["https://my-page.carrd.co/#contact"],
            "strikingly": ["https://abc.mystrikingly.com/"],
            "weebly": ["http://my-site.weebly.com/home.html"],
            "tilda": ["https://my-site.tilda.ws/"],
            "gamma": ["https://my-page.gamma.site/about"],
            "framer": ["https://my-team.framer.app/work"],
        }
        for service, urls in examples.items():
            for url in urls:
                with self.subTest(url=url):
                    self.assertEqual(match_service(url), service)

    def test_homepages_management_and_unrelated_hosts_do_not_count(self):
        for url in (
            "https://sites.google.com/", "https://sites.google.com/view/",
            "https://sites.google.com/view//x", "https://sites.google.com/views/demo",
            "https://sites.google.com//view/site", "https://a.wixsite.com//site",
            "https://my.canva.site//site", "https://sites.google.com/view/%20",
            "https://sites.google.com/view/%00", "https://sites.google.com/view/%xx",
            "https://my.canva.site/%20", "https://a.wixstudio.io/%00", SITES + "/%FF",
            "https://sites.google.com/edit/demo", "https://example.sites.google.com/view/demo",
            "https://wordpress.com/blog", "https://support.wordpress.com/help",
            "https://zh-tw.wordpress.com/about", "https://www.weebly.com/app/help",
            "https://brand.wixsite.com/?site=home", "https://brand.wixstudio.io/#page",
            "https://my.canva.site/", "https://ab.mystrikingly.com/",
            "https://example.org/?url=" + BLOG, "https://sample.blogspot.com.example.org/",
            "https://sample-blogspot.com/", "https://extra.sample.blogspot.com/",
            "https://-sample.blogspot.com/", "https://sample-.wordpress.com/",
            "https://no_spaces.notion.site/", "https://" + "a" * 64 + ".weebly.com/",
        ):
            with self.subTest(url=url):
                self.assertEqual(match_service(url), "")

    def test_malformed_or_ambiguous_urls(self):
        for url in (
            None, 42, "", "sample.blogspot.com", "//sample.blogspot.com",
            "ftp://sample.blogspot.com/", "https://[not-a-host",
            "https://user:secret@sample.wordpress.com/", "https://example.org@sample.blogspot.com/",
            "https://sample.blogspot.com:8443/", "http://sample.blogspot.com:443/",
            "https://sample.blogspot.com:abc/", "https://sample.blogspot.com\\@example.org/",
            BLOG + "\n", BLOG + " space", BLOG + "q" * 4096, SITES + "/../edit",
            SITES + "/%2E%2e/edit", SITES + "%2fedit", SITES + "%5Cedit",
        ):
            with self.subTest(url=url):
                self.assertEqual(match_service(url), "")

    def test_selection_deduplicates_current_keywords_and_rejects_inactive_terms(self):
        self.client["keywords"] = [" " + KW, "", KW, SECOND, " "]
        for days in (3, 7, 30):
            self.assertEqual(selection(self.client, "", days), [KW, SECOND])
            self.assertEqual(selection(self.client, SECOND, days), [SECOND])
        for days in (-1, 0, 1, 31, "7", None):
            with self.subTest(days=days), self.assertRaises(ValueError):
                self.summary(days=days)
        self.snapshot(NOW, [(1, SITES)], keyword=SECOND)
        self.client["keywords"] = [KW]
        with self.assertRaises(ValueError):
            self.summary(SECOND)
        self.assertEqual(self.summary()["snapshots"], 0)

    def test_excludes_other_clients_demo_special_blocks_and_nonpositive_ranks(self):
        self.snapshot(NOW, [(1, WP)], cid="another")
        self.snapshot(NOW, [(1, BLOG)], provider="demo")
        self.snapshot(NOW, [(-1, SITES), (0, WP), (2, "https://other.example/info")],
                      blocks=[SerpBlock("top_stories", 1, "新聞", BLOG)])
        result = self.summary()
        self.assertEqual(result["snapshots"], 1)
        self.assertEqual(result["latest_times"], {KW: NOW.isoformat()})
        self.assertFalse(any(row["hits"] for row in result["platforms"]))

    def test_window_includes_both_endpoints_and_excludes_future(self):
        start = NOW - timedelta(days=3)
        self.snapshot(start - timedelta(seconds=1), [(1, BLOG)])
        self.snapshot(start, [(10, BLOG)])
        self.snapshot(NOW, [(11, BLOG)])
        self.snapshot(NOW + timedelta(seconds=1), [(2, BLOG)])
        result = self.summary(days=3)
        self.assertEqual(result["snapshots"], 2)
        row = result["platforms"][0]
        self.assertEqual((row["best"], row["latest"], row["hits"], row["in_target"]), (10, 11, 2, 1))
        self.assertEqual(row["last_seen"], NOW.isoformat())
        self.assertEqual(self.summary(days=7)["snapshots"], 3)

    def test_best_hit_once_per_snapshot_and_latest_order_precedes_history(self):
        self.cfg.settings["target_rank"] = 5
        self.snapshot(NOW - timedelta(hours=3), [(1, SITES), (3, WP), (10, BLOG)])
        self.snapshot(NOW, [(9, SITES), (6, WP), (8, BLOG), (5, "https://second.blogspot.com/")])
        result = self.summary()
        self.assertEqual(result["target"], 5)
        self.assertEqual([row["id"] for row in result["platforms"][:3]], ["blogger", "wordpress", "sites"])
        blog, wordpress, sites = result["platforms"][:3]
        self.assertEqual(blog["keywords"], {KW: dict(best=5, latest=5, hits=2)})
        self.assertEqual((blog["hits"], blog["in_target"]), (2, 1))
        self.assertEqual((wordpress["best"], wordpress["latest"]), (3, 6))
        self.assertEqual((sites["best"], sites["latest"]), (1, 9))

    def test_missing_in_newest_snapshot_does_not_carry_forward_previous_rank(self):
        self.snapshot(NOW - timedelta(hours=1), [(1, SITES), (9, WP)])
        self.snapshot(NOW, [(2, SITES), (8, WP)])
        self.snapshot(NOW, [(15, BLOG)])  # 同秒的兩次抓取以較新的 ID 為準。
        self.snapshot(NOW, [(1, SITES)], provider="demo")
        result = self.summary()
        self.assertEqual(result["snapshots"], 3)
        self.assertEqual([row["id"] for row in result["platforms"][:3]], ["blogger", "sites", "wordpress"])
        sites = result["platforms"][1]
        self.assertIsNone(sites["latest"])
        self.assertEqual(sites["keywords"][KW], dict(best=1, hits=2, latest=None))
        self.assertEqual(sites["last_seen"], NOW.isoformat())

    def test_latest_is_computed_per_keyword_even_when_fetch_times_differ(self):
        self.client["keywords"] = [SECOND, KW, SECOND]
        earlier = NOW - timedelta(days=1)
        self.snapshot(earlier, [(1, BLOG)], keyword=SECOND)
        self.snapshot(earlier, [(4, BLOG)])
        self.snapshot(NOW, keyword=SECOND)
        result = self.summary()
        self.assertEqual((result["terms"], result["snapshots"]), (2, 3))
        self.assertEqual(result["latest_times"], {KW: earlier.isoformat(), SECOND: NOW.isoformat()})
        blog = result["platforms"][0]
        self.assertEqual((blog["latest"], blog["best"], blog["hits"]), (4, 1, 2))
        self.assertEqual(blog["keywords"][SECOND], dict(best=1, hits=1, latest=None))
        scoped = self.summary(SECOND)
        self.assertEqual(scoped["snapshots"], 2)
        self.assertIsNone(scoped["platforms"][0]["latest"])
        self.assertNotIn(KW, scoped["platforms"][0]["keywords"])

    def test_no_data_preserves_directory_order_and_unknown_ranks(self):
        self.client["keywords"] = []
        result = self.summary()
        self.assertEqual((result["snapshots"], result["terms"], result["latest_times"]), (0, 0, {}))
        self.assertEqual([row["id"] for row in result["platforms"]], list(SERVICES))
        for row in result["platforms"]:
            self.assertEqual((row["best"], row["latest"], row["last_seen"]), (None, None, ""))
            self.assertEqual((row["hits"], row["in_target"], row["keywords"]), (0, 0, {}))

    def test_equal_latest_ranks_use_target_hits_as_tiebreaker(self):
        self.client["keywords"].append(SECOND)
        self.snapshot(NOW - timedelta(days=1), [(3, BLOG), (12, SITES)])
        self.snapshot(NOW, [(5, SITES)])
        self.snapshot(NOW, [(5, BLOG)], keyword=SECOND)
        result = self.summary()
        self.assertEqual([(p["id"], p["latest"], p["in_target"]) for p in result["platforms"][:2]],
                         [("blogger", 5, 2), ("sites", 5, 1)])
