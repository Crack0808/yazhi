"""避免用固定清單冒充探索，離線檢查任意服務名稱、證據合併、入口與排名。"""
import secrets
from unittest.mock import patch

from serpwatch import host_tavily
from serpwatch.direct_http import APIError
from test_core import Base, KW


def doc(url, body, title="Create a public website"):
    return dict(url=url, title=title, raw_content=body, score=0.99)


class DiscoveryTests(Base):
    def setUp(self):
        super().setUp()
        self.brand = "custom" + secrets.token_hex(4)
        self.domain = self.brand + ".org"
        self.base = "https://" + self.domain
        self.key = "tvly-" + "demo" * 6
        self.stub("serpwatch.tavily_grant.key").return_value = self.key
        self.request = self.stub("serpwatch.host_tavily.request")
        self.ranks = {self.domain: 86, self.brand + ".page": 7654, "review.org": 1}
        self.stub("serpwatch.host_reference.lookup").side_effect = lambda cfg, hosts: {
            "updated": "2026-12-15", "ranks": {k: {"rank": v, "subnets": 948} for k, v in self.ranks.items() if k in hosts}}
        self.body = ("Build your own website and publish it for everyone. Example: yoursite." +
                     self.domain + ". [Create your website](/start)")

    def stub(self, target):
        m = patch(target)
        self.addCleanup(m.stop)
        return m.start()

    def run_topic(self, *pages, topic="zh"):
        self.request.side_effect = [(dict(results=docs), {}) if isinstance(docs, list) else docs for docs in pages]
        batch = host_tavily.search(self.cfg, topic, host_tavily.exclusions(self.store, topic))
        host_tavily.save(self.store, topic, batch)
        return host_tavily.overview(self.cfg, self.store, topic)

    def test_dynamic_domain_is_not_in_catalog_and_entry_is_the_real_button(self):
        result = self.run_topic([doc(self.base, self.body + " Raw-Payload-Not-For-Storage")])
        self.assertEqual(result["scan"]["requests"], 1)
        self.assertFalse(result["candidates"])
        self.assertEqual([s["domain"] for s in result["shortlist"]], [self.domain])
        site, = result["new_platforms"]
        self.assertEqual((site["name"], site["rank"], site["entry"]), (self.domain, 86, self.base + "/start"))
        self.assertNotIn(self.domain, [s["domain"] for s in result["other"]])
        self.assertEqual(site["evidence"], "discovered")
        self.assertEqual(len(site["references"]), 1)
        self.assertEqual(self.request.call_args.args, ("POST", "https://api.tavily.com/search"))
        body = self.request.call_args.kwargs["json_body"]
        self.assertEqual(body["include_raw_content"], "markdown")
        self.assertIn("wordpress.com", body["exclude_domains"])
        self.assertNotIn(self.domain, body["exclude_domains"])
        self.assertNotIn(KW, str(body))
        saved = "\n".join(self.store.conn.iterdump())
        for value in ("Raw-Payload-Not-For-Storage", self.key):
            self.assertNotIn(value, saved)
        self.assertFalse(host_tavily.overview(self.cfg, self.store, "en")["new_platforms"])

    def test_second_pass_restricts_domains_and_ranks_exact_hosted_domain(self):
        article = "https://help." + self.domain + "/publishing"
        provider = [doc(article, "Publish a public website using yourname." + self.brand + ".page")]
        extra = [doc(self.base + "/pricing", "[Get started](https://app." + self.domain + "/signup)"),
                 doc("https://review.org/", "Create your site: yoursite.review.org [Sign up](/start)")]
        report = self.run_topic(provider, extra)
        item, = report["new_platforms"]
        self.assertEqual(item["domain"], self.brand + ".page")
        self.assertEqual(item["rank"], 7654)
        self.assertEqual(item["entry"], "https://app." + self.domain + "/signup")
        self.assertEqual(item["references"], [article, self.base + "/pricing"])
        self.assertEqual(report["scan"]["requests"], 2)
        self.assertEqual(self.request.call_args.kwargs["json_body"]["include_domains"], [self.domain])
        self.assertFalse(host_tavily.overview(self.cfg, self.store, "zh", 1000)["new_platforms"])
        del self.ranks[self.brand + ".page"]
        self.assertFalse(host_tavily.overview(self.cfg, self.store, "zh")["shortlist"])
        self.assertEqual(self.request.call_count, 2)

    def test_traditional_chinese_relative_link_markup_and_public_path(self):
        body = (f"建立自己的網站並公開，網址為 {self.domain}/你的名字。"
                '<a href="/templates">選擇範本</a>')
        report = self.run_topic([doc(self.base + "/zh-tw/features", body, "個人網站")])
        self.assertEqual(report["new_platforms"][0]["entry"], self.base + "/templates")

    def test_official_tutorial_can_supply_hosting_and_entry_only_after_product_confirmation(self):
        guide = doc(self.base + "/blog/how-to-make-personal-website",
                    "Build a public website on yourname." + self.brand + ".page. "
                    "[Start building your website](/prompt-input/)")
        landing = doc(self.base + "/zh", "Build and publish a public website.")
        self.assertFalse(self.run_topic([guide])["new_platforms"])
        self.assertFalse(self.run_topic([doc(self.base, "Build your website", "Build a website")],
                                        [guide])["new_platforms"])
        report = self.run_topic([landing], [guide])
        item, = report["new_platforms"]
        self.assertEqual(item["entry"], self.base + "/prompt-input/")
        self.assertEqual(item["domain"], self.brand + ".page")
        self.assertEqual(item["references"], [landing["url"], guide["url"]])
        self.assertEqual(item["rank"], 7654)

    def test_supplement_rejects_third_party_reviews_and_ordinary_blog_posts(self):
        landing = doc(self.base, "Build and publish a public website.")
        extra = [doc("https://unrelated.org/blog/how-to-build-website", self.body),
                 doc(self.base + "/blog/create-a-business-website", self.body, "Website builders compared"),
                 doc(self.base + "/blog/my-post", self.body)]
        self.assertFalse(self.run_topic([landing], extra)["new_platforms"])

    def test_incomplete_or_inappropriate_sources_do_not_get_buttons(self):
        for url, text, title in (
            ("/reviews", self.body, "Top 10 website builders"),
            ("", self.body, "Best website builders"),
            ("", self.body + " You cannot publish public pages.", "Website builder"),
            ("", self.body + " Publishing requires a paid plan.", "Website builder"),
            ("", self.body + " This is a staging subdomain.", "Website builder"),
            ("", self.body.replace("/start", "https://other.org/start"), "Builder"),
            ("", self.body.replace("/start", "/start?token=private"), "Builder"),
            ("", self.body.replace("/start", "/api/create"), "Website builder"),
            ("", self.body.replace(self.domain, "review.org"), "Website builder"),
            ("", self.body.replace(self.domain, self.domain + ".unrelated.org"), "Website builder"),
            ("", self.body.split("[")[0], "Website builder"),
            ("", self.body + self.key, "Website builder"),
            ("", self.body.replace("yoursite.", ""), "Website builder"),
            ("", f"[Get started](/signup) yourname.{self.domain}", "Your account"),
        ):
            with self.subTest(title=title, url=url):
                data = self.run_topic([doc(self.base + url, text, title)], [])
                self.assertFalse(data["new_platforms"])
                self.assertFalse(data["shortlist"])

    def test_results_are_accumulated_without_mislabeling_and_restrictions_retire_an_entry(self):
        self.run_topic([doc(self.base, self.body)])
        next_report = self.run_topic([doc("https://another.org/", "blog", "Unreadable")])
        self.assertIn(self.domain, self.request.call_args.kwargs["json_body"]["exclude_domains"])
        self.assertEqual(next_report["history"][0]["domain"], self.domain)
        self.assertFalse(next_report["new_platforms"])
        self.assertFalse(next_report["shortlist"])
        changed = self.run_topic([doc(self.base, self.body + " Private only.")])
        self.assertFalse(changed["history"])
        self.assertFalse(changed["new_platforms"])

    def test_second_query_error_keeps_complete_results_and_never_leaks_diagnostics(self):
        data = self.run_topic([doc(self.base, self.body), doc("https://other.org/", "Build your website")],
                              APIError(429, {"details": self.key}))
        self.assertTrue(data["scan"]["partial"])
        self.assertEqual(len(data["new_platforms"]), 1)
        self.assertNotIn(self.key, str(data))
        with self.assertRaises(ValueError):
            self.run_topic(APIError(500))
        self.assertEqual(host_tavily.overview(self.cfg, self.store, "zh")["new_platforms"], data["new_platforms"])

    def test_saved_link_is_revalidated_offline(self):
        self.run_topic([doc(self.base, self.body)])
        self.store.conn.execute("UPDATE builder_finds SET entry='https://other.org/signup'")
        self.assertFalse(host_tavily.overview(self.cfg, self.store, "zh")["new_platforms"])
        self.request.assert_called_once()

    def test_public_url_described_as_domain_followed_by_username(self):
        landing = doc(self.base + "/features/link-in-bio", "Create a public link in bio page.")
        def detail(domain):
            return doc(self.base + "/link-in-bio/social",
                       f"Your profile URL is {domain} followed by your username. [Get started for free](/register)")
        for domain in ("other.org", "other." + self.domain, self.domain + ".other.org"):
            self.assertFalse(self.run_topic([landing], [detail(domain)])["new_platforms"])
        item, = self.run_topic([landing], [detail(self.domain)])["new_platforms"]
        self.assertEqual(item["entry"], self.base + "/register")
        self.assertEqual(item["domain"], self.domain)

    def test_signup_requires_explicit_app_and_support_cross_references(self):
        landing = doc(self.base, "Create a public personal page.")
        hub, app = "https://help." + self.domain + "/", "https://app." + self.domain
        guide = doc(hub + "articles/1", f"Your page address is {self.domain}/yourname. [Settings]({app}/settings)")
        faq = "https://promotion." + self.domain + "/faq"
        signup = f"[Sign up]({app}/signup)"
        help_link = f"[Help]({hub})"
        hints = doc(faq, signup + " " + help_link, "Frequently asked questions")
        for rows in ([hints], [guide, doc(faq, signup)], [guide, doc(faq, help_link)],
                     [guide, doc(faq, signup.replace("/signup", "/signup?redirect=other") + help_link)],
                     [guide, doc(faq, signup.replace("app.", "admin.") + help_link)],
                     [guide, doc(faq + "/user", signup + help_link)],
                     [doc(hub + "articles/1", self.domain + "/yourname"), hints]):
            self.assertFalse(self.run_topic([landing], rows)["new_platforms"])
        for rows in ([guide, hints], [hints, guide]):
            item, = self.run_topic([landing], rows)["new_platforms"]
            self.assertEqual(item["entry"], app + "/signup")
            self.assertNotIn(faq, str(item))

    def test_rounds_reuse_evidence_skip_empty_queries_and_exclude_earlier_providers(self):
        self.run_topic([doc("https://earlier.org/", "Publish on yourname.earlier.org [Start now](/signup)")])
        previous = host_tavily.exclusions(self.store, "mixed")
        self.assertIn("earlier.org", previous)
        self.request.reset_mock()
        self.request.side_effect = [(dict(results=docs), {}) for docs in (
            [doc(self.base, "Create a public website.")], [], [],
            [doc(self.base + "/help", self.body)])]
        batch = host_tavily.search(self.cfg, "mixed", previous, rounds=3)
        self.assertEqual([r["status"] for r in batch.rounds], ["ok", "empty", "ok"])
        self.assertEqual([r["added"] for r in batch.rounds], [1, 0, 0])
        self.assertEqual(self.request.call_count, 4)
        for call in self.request.call_args_list[2:]:
            self.assertIn(self.domain, call.kwargs["json_body"]["exclude_domains"])
        host_tavily.save(self.store, "mixed", batch)
        info = host_tavily.overview(self.cfg, self.store, "mixed")
        self.assertEqual([p["domain"] for p in info["history"]], ["earlier.org"])
        self.assertEqual([p["domain"] for p in info["new_platforms"]], [self.domain])
        self.assertEqual(host_tavily.next_offset(self.store, "mixed"), 3)
        self.assertEqual(len(host_tavily._exclude([f"test{n}.org" for n in range(200)], {}, batch.discovery)), 150)

    def test_incomplete_round_does_not_advance_past_unanswered_keyword(self):
        self.request.side_effect = [(dict(results=[doc(self.base, self.body)]), {}), APIError(429)]
        first = host_tavily.search(self.cfg, "mixed", rounds=5)
        host_tavily.save(self.store, "mixed", first)
        pos = host_tavily.next_offset(self.store, "mixed")
        self.assertEqual(pos, 1)
        self.request.side_effect = [(dict(results=[doc(self.base, self.body)]), {})]
        second = host_tavily.search(self.cfg, "mixed", offset=pos)
        self.assertEqual(second.rounds[0]["query"], first.rounds[1]["query"])

