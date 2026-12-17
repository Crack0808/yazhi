"""被動檢查搜尋結果中的建頁入口，不發出網路請求。"""
import unittest

from serpwatch.builder_links import entry_url, publisher


class BuilderLinksTests(unittest.TestCase):
    def test_provider_scope_and_official_article_paths(self):
        for url, root in {
            "https://makerhub.com/": "makerhub.com",
            "https://www.makerhub.com/en/features/website-builder": "makerhub.com",
            "https://support.makerhub.com/hc/en-us/articles/123-how-to-publish-a-blog": "makerhub.com",
            "https://makerhub.com/hc/en-us/articles/123": "makerhub.com",
            "https://help.makerhub.com.tw/zh-TW/如何建站": "makerhub.com.tw",
            "https://DOCS.MAKERHUB.co.uk/how-to-publish": "makerhub.co.uk",
            "https://makerhub.io/zh-Hant/help/%E7%B6%B2%E7%AB%99": "makerhub.io",
            "https://makerhub.dev/free-website-builder/": "makerhub.dev",
        }.items():
            with self.subTest(url=url):
                self.assertEqual(publisher(url), root)

    def test_reject_user_sites_comparison_pages_accounts_and_ambiguous_hosts(self):
        for url in (
            None, 42, "", "https://makerhub.com/@foo", "http://makerhub.com/",
            "https://alice.makerhub.com/", "https://reviews.makerhub.io/",
            "https://makerhub.com/blog/guide", "https://makerhub.com/reviews/best",
            "https://docs.makerhub.com/users/guide", "https://docs.makerhub.com/wp-admin/",
            "https://makerhub.com/admin", "https://app.makerhub.com/login",
            "https://makerhub.com/account", "https://makerhub.com/help/compare-tools",
            "https://makerhub.com/strange", "https://makerhub.com:443/help",
            "https://makerhub.com./help", "https://www.makerhub.dev/help#token",
            "https://makerhub.com/?token=xxx", "https://help.makerhub.io/api/users",
            "https://www.makerhub.com/../help", "https://makerhub.com/%2e%2e/help",
            "https://docs.makerhub.com/hidden%0d%0a", "https://www.makerhub.com/%c0%af",
            "https://user@makerhub.dev/", "https://app.makerhub.com.attacker.net/",
            "https://www.makérhub.com/", "https://www.xn--bcher-kva.com/",
            "https://127.0.0.1/", "https://[::1]/", "https://2130706433/",
            "https://docs.makerhub.local/", "https://docs.makerhub.onion/",
            "https://docs.github.io/", "https://help.pages.dev/", "https://help.sslip.io/",
            "https://co.uk/", "https://admin.makerhub.co.uk/", "https://gov.uk/",
            "https://makerhub.com\\@attacker.org/", "https://makerhub.com\t/", "https://[::",
        ):
            with self.subTest(url=url):
                self.assertEqual(publisher(url), "")

    def test_explicit_same_provider_link_and_relative_path(self):
        for guide, link, expected in (
            ("https://about.me/pricing", "https://about.me/signup/start", "https://about.me/signup/start"),
            ("https://linktr.ee/", "https://linktr.ee/register", "https://linktr.ee/register"),
            ("https://makerhub.dev/", "./start", "https://makerhub.dev/start"),
            ("https://makerhub.dev/", "/signup", "https://makerhub.dev/signup"),
            ("https://www.makerhub.com/features", "templates/", "https://www.makerhub.com/templates/"),
            ("https://makerhub.com/help/publish", "/zh-TW/create-site", "https://makerhub.com/zh-TW/create-site"),
            ("https://docs.makerhub.io/publish", "/signup", "https://docs.makerhub.io/signup"),
            ("https://support.makerhub.com.tw/hc/en-us/articles/site", "https://APP.MAKERHUB.COM.TW/",
             "https://app.makerhub.com.tw/"),
            ("https://help.makerhub.co.uk/start", "https://www.makerhub.co.uk/sites/new",
             "https://www.makerhub.co.uk/sites/new"),
            ("https://www.makerhub.com/", "https://dashboard.makerhub.com/editor",
             "https://dashboard.makerhub.com/editor"),
        ):
            with self.subTest(link=link):
                self.assertEqual(entry_url(guide, link), expected)

    def test_no_invented_destinations_or_ambiguous_links(self):
        guide = "https://help.makerhub.co.uk/publish"
        for href in (
            None, [], "", "https://", "https:///signup", "https:/signup", "//makerhub.co.uk/signup",
            "https://makerhub.co.uk/", "https://makerhub.co.uk/anything", "https://docs.makerhub.co.uk/start",
            "https://wrong.co.uk/signup", "https://makerhub.co.uk.attacker.co.uk/templates",
            "https://user.makerhub.co.uk/start", "https://app.makerhub.co.uk@other.co.uk/create",
            "https://app.makerhub.co.uk:8000/", "http://makerhub.co.uk/start", "https://localhost/start",
            "https://[::1]/signup", "http://127.0.0.1:8080/register", "javascript:alert(1)",
            "/login", "/wp-admin", "/delete", "/new?redirect=bad", "/new#", "/join/123456789",
            "/api/signup", "/logout", "/new/token", "/editor/delete", "/start/CREDENTIAL",
            "/new/./post?token=x", "/../new", "/%2e%2e/new", "/%252fnew", "/a//new",
            "/start;session=secret", "/start#abcd", " /start", "\x00/new", "/signup\\evil",
        ):
            with self.subTest(href=href):
                self.assertEqual(entry_url(guide, href), "")
        self.assertEqual(entry_url("https://makerhub.com/blog/post", "/create"), "")
