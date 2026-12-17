"""建頁推薦只來自核對過的平台，排名來自實際作品託管網域。"""
from unittest.mock import patch
from urllib.parse import urlsplit

from serpwatch import host_entries, host_tavily
from serpwatch.hosts import SERVICES, match_service
from test_core import Base


class EntryTests(Base):
    def setUp(self):
        super().setUp()
        self.lookup = patch("serpwatch.host_reference.lookup")
        self.ref = self.lookup.start()
        self.addCleanup(self.lookup.stop)
        self.ranks = {"wordpress.com": 5, "blogspot.com": 100, "sites.google.com": 101, "wixsite.com": 200,
                      "wix.com": 10, "framer.app": 20, "gamma.site": 10, "myportfolio.com": 4,
                      "review.org": 1, "google.com": 2, "vocus.cc": 10001, "unknown.org": 3}

        def lookup(cfg, domains):
            return {"updated": "2026-12-16T12:34:56",
                    "ranks": {k: {"rank": n, "subnets": 123} for k, n in self.ranks.items() if k in domains}}
        self.ref.side_effect = lookup

    def run_search(self, *items):
        data = {"results": [dict(title=title, url=url, content=summary) for title, url, summary in items]}
        with patch("serpwatch.tavily_grant.key", return_value="tvly-" + "demo" * 6), \
                patch("serpwatch.host_tavily.request", return_value=(data, {})):
            host_tavily.save(self.store, "zh", host_tavily.search(self.cfg, "zh"))

    def overview(self, top=100):
        return host_tavily.overview(self.cfg, self.store, "zh", top)

    def test_catalog_includes_only_verified_platforms_with_rank_and_no_known_restriction(self):
        self.assertEqual(set(SERVICES), set(host_entries.ENTRIES))
        for key, entry in host_entries.ENTRIES.items():
            self.assertTrue(entry.step and entry.action and SERVICES[key].guide.startswith("https://"))
            self.assertEqual(urlsplit(entry.url).scheme, "https")
            self.assertIsNone(urlsplit(entry.url).username)
            self.assertEqual(host_entries.identify(entry.url), key, key)
            self.assertFalse(match_service(entry.url), key)
        catalog = self.overview()
        self.assertEqual(catalog["shortlist_origin"], "catalog")
        self.assertEqual([x["id"] for x in catalog["shortlist"]], ["wordpress", "blogger"])
        self.assertEqual([x["rank"] for x in catalog["shortlist"]], [5, 100])
        by_id = {x["id"]: x for x in catalog["other"]}
        self.assertEqual(by_id["wix"]["rank"], 200)
        for excluded in ("notion", "wix", "gamma", "framer", "portfolio", "vocus"):
            self.assertFalse(by_id[excluded]["qualified"])
            self.assertTrue(by_id[excluded]["reason"])
        self.assertNotIn("vocus", [x["id"] for x in self.overview(10000)["shortlist"]])
        self.assertIn("vocus", [x["id"] for x in self.overview(100000)["shortlist"]])
        self.ranks.clear()
        self.assertFalse(self.overview()["shortlist"])

    def test_mentions_cannot_supply_the_entry_or_rank_and_official_link_takes_precedence(self):
        self.run_search(("比較 Google Sites 與 Blogger", "https://review.org/lists", "WordPress.com 私人摘要"),
                        ("更多平台", "https://review.org/more", "Wix"),
                        ("發布方式", "https://support.google.com/sites/answer/123", ""),
                        ("網誌說明", "https://support.google.com/blogger/answer/456", ""),
                        ("官網", "https://wordpress.com/support/", ""))
        data = self.overview()
        self.assertEqual(data["shortlist_origin"], "tavily")
        self.assertEqual(len(data["matches"]), 4)
        self.assertEqual(data["sources"], 3)
        self.assertEqual([s["id"] for s in data["shortlist"]], ["wordpress", "blogger"])
        self.assertEqual(data["shortlist"][0]["entry"], "https://wordpress.com/start")
        self.assertEqual(data["shortlist"][0]["evidence"], "domain")
        self.assertEqual(data["shortlist"][1]["entry"], "https://www.blogger.com/")
        self.assertNotIn("私人摘要", "\n".join(self.store.conn.iterdump()))
        self.assertEqual(len(self.overview(1000)["shortlist"]), 4)
        self.assertEqual(data["candidates"][0]["domain"], "review.org")
        self.assertNotIn("entry", data["candidates"][0])
        self.run_search(("全新服務", "https://unknown.org/create", ""))
        self.assertEqual(self.overview()["matches"], [])
        self.assertFalse(self.overview()["shortlist"])
        self.assertEqual(self.store.conn.execute("SELECT count(*) FROM builder_mentions").fetchone()[0], 0)

    def test_unknown_sources_never_become_entries_and_old_cached_results_still_work(self):
        self.run_search(("免費建站", "https://wordpress.com.unknown.org/create", "yourwordpress.com.fake"),
                        ("註冊", "https://support.google.com.unknown.org/blogger/answer/456", ""))
        self.assertFalse(self.overview()["matches"])
        host_tavily.save(self.store, "zh", [dict(domain="review.org", url="https://review.org/guide",
                                                 title="使用 Google Sites 建立網站", score=1.0)])
        self.ranks.pop("sites.google.com")
        data = self.overview(1000)
        self.assertEqual(data["matches"][0]["id"], "sites")
        self.assertEqual(data["matches"][0]["evidence"], "mention")
        self.assertIsNone(data["matches"][0]["rank"])
        self.assertFalse(data["shortlist"])

    def test_known_article_link_formats_are_distinct_from_management_screens(self):
        for key, url in {"medium": "https://medium.com/@sample/my-story-abcdefabcdef",
                         "hackmd": "https://hackmd.io/@sample/Note_123",
                         "vocus": "https://vocus.cc/article/" + "a" * 24,
                         "portfolio": "https://sample.myportfolio.com/",
                         "tumblr": "https://sample.tumblr.com/about"}.items():
            self.assertEqual(match_service(url), key)
        for url in ("https://medium.com/me/stories", "https://hackmd.io/@sample",
                    "https://vocus.cc/article/bad", "https://vocus.cc/help_center/123",
                    "https://www.tumblr.com/dashboard", "https://help.myportfolio.com/docs"):
            self.assertFalse(match_service(url))

