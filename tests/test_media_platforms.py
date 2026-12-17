"""平台入口、登入身分與結果網址的本機驗證，不會連線到外部網站。"""
import unittest
from urllib.parse import urlsplit

from serpwatch.media_platforms import (
    BROWSER_PLATFORMS, assisted, browser_destination, public_url, valid_identity,
)
from serpwatch.plan import PLATFORMS


PROFILES = {
    "vocus": "https://vocus.cc/user/editor",
    "pixnet": "https://editor.pixnet.net/blog",
    "medium": "https://medium.com/@editor",
    "youtube": "https://www.youtube.com/@editor",
    "x": "https://x.com/editor",
    "threads": "https://www.threads.com/@editor",
    "instagram": "https://www.instagram.com/editor",
    "facebook": "https://www.facebook.com/profile.php?id=12345",
    "linkedin": "https://www.linkedin.com/in/editor/",
    "github": "https://github.com/editor",
    "wikipedia": "https://zh.wikipedia.org/wiki/User:Editor",
}

PUBLIC = {
    "vocus": "https://vocus.cc/article/6b0698b1fd8978000197ff49",
    "pixnet": "https://editor.pixnet.net/blog/posts/1234",
    "medium": "https://medium.com/@editor/example-abcdef123456",
    "104": "https://www.104.com.tw/company/1abc",
    "youtube": "https://www.youtube.com/watch?v=AaBbCcDdEe0",
    "x": "https://x.com/editor/status/123456",
    "threads": "https://www.threads.com/@editor/post/Example",
    "instagram": "https://www.instagram.com/p/Example/",
    "facebook": "https://www.facebook.com/permalink.php?story_fbid=ABC123&id=12345",
    "linkedin": "https://www.linkedin.com/feed/update/urn:li:activity:12345/",
    "github": "https://gist.github.com/editor/abcdabcdabcdabcdabcdabcdabcdabcd",
    "podcast": "https://open.spotify.com/episode/Abcdef123",
    "press": "https://www.prnewswire.com/news-releases/article-123.html",
    "crunchbase": "https://www.crunchbase.com/organization/example",
    "wikipedia": "https://zh.wikipedia.org/wiki/範例",
}


class MediaPlatformTests(unittest.TestCase):
    def test_catalog_is_complete_and_private_routes_are_not_receipts(self):
        self.assertEqual(set(BROWSER_PLATFORMS), {p["id"] for p in PLATFORMS})
        self.assertEqual(set(PUBLIC), set(BROWSER_PLATFORMS))
        for platform, site in BROWSER_PLATFORMS.items():
            with self.subTest(platform=platform):
                self.assertIn(site["capability"], ("auto", "assist", "manage"))
                self.assertTrue(site["hint"] and site["login_hint"])
                host = urlsplit(site["home"]).hostname.removeprefix("www.")
                self.assertEqual(browser_destination(platform), "Chrome · " + host)
                for link in (site["home"], site["login"]):
                    self.assertEqual(urlsplit(link).scheme, "https")
                    self.assertFalse(valid_identity(platform, link), link)
                    self.assertEqual(public_url(platform, link), "", link)

    def test_manual_or_update_requires_browser_confirmation(self):
        for platform, site in BROWSER_PLATFORMS.items():
            with self.subTest(platform=platform):
                account = dict(platform=platform, mode="browser")
                self.assertEqual(assisted(account), site["capability"] != "auto")
                self.assertTrue(assisted(dict(account, manual=1)))
                self.assertTrue(assisted(account, update=True))
                self.assertFalse(assisted(dict(account, mode="webhook")))
        self.assertFalse(assisted(None))

    def test_identity_must_be_a_canonical_profile_on_selected_platform(self):
        for platform, url in PROFILES.items():
            with self.subTest(platform=platform):
                self.assertTrue(valid_identity(platform, url))
                self.assertFalse(valid_identity(platform, url.replace("https:", "http:")))
                self.assertFalse(valid_identity(platform, url + "#fragment"))
                for other in BROWSER_PLATFORMS:
                    if platform != other:
                        self.assertFalse(valid_identity(other, url), (other, url))
        self.assertFalse(valid_identity("unknown", PROFILES["x"]))

    def test_reserved_routes_cannot_identify_a_person_or_a_public_article(self):
        for platform, url in (
            ("x", "https://x.com/home"),
            ("instagram", "https://www.instagram.com/accounts"),
            ("facebook", "https://www.facebook.com/settings"),
            ("github", "https://github.com/login"),
        ):
            with self.subTest(url=url):
                self.assertFalse(valid_identity(platform, url))
        for route in ("settings/profile", "notifications/subscriptions", "marketplace/actions", "features/actions"):
            with self.subTest(route=route):
                self.assertEqual(public_url("github", "https://github.com/" + route), "")

    def test_receipts_remove_tracking_and_stay_within_platform(self):
        for platform, url in PUBLIC.items():
            with self.subTest(platform=platform):
                supplied = url + ("&" if "?" in url else "?") + "utm_source=test&token=remove#fragment"
                self.assertEqual(public_url(platform, supplied, PROFILES.get(platform, "")), url)
                self.assertEqual(public_url(platform, url), url)
                for other in BROWSER_PLATFORMS:
                    if platform != other:
                        self.assertEqual(public_url(other, url), "", (other, url))

    def test_only_public_identifiers_survive_in_query_strings(self):
        self.assertEqual(public_url("youtube", "https://youtu.be/AaBbCcDdEe0?si=remove"), PUBLIC["youtube"])
        self.assertEqual(public_url("x", PUBLIC["x"].replace("x.com", "twitter.com")), PUBLIC["x"])
        self.assertEqual(public_url("facebook", "https://www.facebook.com/watch?v=123&ref=remove"),
                         "https://www.facebook.com/watch?v=123")
        self.assertEqual(public_url("youtube", PUBLIC["youtube"] + "&v=12345678901"), "")
        self.assertEqual(public_url("facebook", PUBLIC["facebook"] + "&id=67890"), "")
        self.assertEqual(public_url("facebook", "https://www.facebook.com/story.php?story_fbid=123"), "")

    def test_different_author_on_personal_link_is_rejected(self):
        for platform in ("pixnet", "medium", "x", "threads", "github"):
            with self.subTest(platform=platform):
                other = PUBLIC[platform].replace("editor", "different")
                self.assertEqual(public_url(platform, other, PROFILES[platform]), "")

    def test_malformed_or_non_public_receipts_are_discarded(self):
        for url in (None, "", "javascript:alert(1)", "http://vocus.cc/article/6b0698b1fd8978000197ff49",
                    PUBLIC["vocus"].replace("vocus.cc", "vocus.cc.example.org"),
                    PUBLIC["vocus"].replace("vocus.cc", "person@vocus.cc"),
                    PUBLIC["vocus"].replace("vocus.cc", "vocus.cc:8443"),
                    PUBLIC["vocus"] + "?ref=" + "a" * 4096):
            with self.subTest(url=str(url)[:100]):
                self.assertEqual(public_url("vocus", url), "")
        for segment in ("../secret", "%2e%2e/secret", "a%2Fb", "a%5Cb", "a%00b", "a%3Fb", "a%23b", "User%3AEditor"):
            with self.subTest(segment=segment):
                self.assertEqual(public_url("wikipedia", "https://zh.wikipedia.org/wiki/" + segment), "")
