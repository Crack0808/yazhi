"""公開跨作者標籤頁，只用離線官方說明樣本。"""
import unittest
from pathlib import Path
from unittest.mock import patch

from serpwatch import host_tavily as tv, sitewide_tags
from serpwatch.store import Store


GUIDE = "https://help.creators.org/articles/tagging-your-works"
AUTHOR = "You can add your own tags to your public posts."
PUBLIC = "A public tag page displays posts from all users with the same tag."
STUDIO = "https://creators.org/my/works"


def doc(body, url=GUIDE, title="Tagging your work"):
    return dict(title=title, url=url, content=body)


class SitewideTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(":memory:"))
        self.db = self.store.conn
        self.addCleanup(self.db.close)
        ref = patch("serpwatch.host_reference.lookup", return_value={
            "updated": "today", "ranks": {"creators.org": {"rank": 175, "subnets": 30}}})
        ref.start()
        self.addCleanup(ref.stop)

    def batch(self, *rows):
        with patch.object(tv, "request", return_value=({"results": list(rows)}, {})):
            scan = tv.search(None, tv.SITEWIDE, keyless=True)
        tv.save(self.store, tv.SITEWIDE, scan)
        return tv.overview(None, self.store, tv.SITEWIDE)

    def test_independent_evidence_same_website_no_individual_blog_feeds_or_search(self):
        for body in [AUTHOR, PUBLIC, AUTHOR + " Your public blog has a tag page for every tag.",
                     AUTHOR + " See a feed of posts from all users with that tag.",
                     AUTHOR + " Searches show all public posts across the site with that tag.",
                     AUTHOR + PUBLIC + " Only administrators can add tags.",
                     AUTHOR + PUBLIC + " You may only use existing tags.",
                     AUTHOR + " A public tag page does not display posts from other users.",
                     AUTHOR + " A public tag page displays posts. Site-wide search shows posts from other writers.",
                     "可為自己的公開作品加上標籤。公開標籤頁只會顯示自己的作品，所有使用者都可以查看。",
                     AUTHOR + PUBLIC + " Members only.", AUTHOR + PUBLIC + " tvly-fake",
                     "Add tags on your blog. All users can see the public tag page on your site."]:
            self.assertFalse(self.batch(doc(body))["matches"], body)
        self.assertFalse(self.batch(doc(AUTHOR), doc(PUBLIC, "https://help.other.org/guide/tagging"))["matches"])
        info = self.batch(doc(AUTHOR), doc(PUBLIC, "https://help.creators.org/articles/tag-pages"))
        self.assertEqual(info["shortlist"][0]["entry"], "")
        self.assertEqual(info["shortlist"][0]["archive"], "https://help.creators.org/articles/tag-pages")
        self.assertEqual(tv.exclusions(self.store, tv.SITEWIDE), ["creators.org"])
        self.assertTrue(tv.recent(self.store, tv.SITEWIDE))
        for topic in (tv.TAGS, tv.AUTHORS, tv.CATALOG, tv.MIXED):
            self.assertFalse(tv.recent(self.store, topic))
            self.assertFalse(tv.exclusions(self.store, topic))

    def test_chinese_cross_creator_and_explicit_workspace(self):
        row = doc("你可以在自己的公開作品加上主題標籤。全站標籤頁面彙整不同創作者的公開作品。"
                  f"[管理我的作品]({STUDIO})", title="作品標籤")
        site, = self.batch(row)["shortlist"]
        self.assertEqual(site["entry"], STUDIO)
        self.assertEqual(site["action"], "管理我的作品")
        self.db.execute("UPDATE sitewide_tags SET workspace='https://other.org/my/works'")
        self.assertFalse(next(sitewide_tags.sites(self.db))["entry"])
        self.db.execute("UPDATE sitewide_tags SET archive_guide='https://creators.org/tags/private'")
        self.assertFalse(list(sitewide_tags.sites(self.db)))

    def test_story_tags_and_distinct_rounds(self):
        hit = self.batch(doc("You can add tags to your public stories. "
                             "A public tag page lists stories by different writers."))
        self.assertEqual(hit["shortlist"][0]["domain"], "creators.org")
        queries = [q for offset in (0, 5) for q in tv.rotation(tv.SITEWIDE, offset, 5)]
        self.assertEqual(len(set(queries)), 10)

    def test_vocus_requires_distinct_authors_and_articles_and_forgets_original_page(self):
        title = "#攝影 - 推薦內容｜方格子 vocus"
        item = doc("", "https://vocus.cc/collection", title)
        def publication(writer, article):
            return f"[作者](/user/{writer*24}) [文章](/article/{article*24})"
        start = "含有「攝影」共 30 篇內容\n" + publication("a", "1")
        for extra in (publication("a", "2"), publication("b", "1")):
            self.assertFalse(self.batch(dict(item, raw_content=start + extra))["matches"])
        item["raw_content"] = start + publication("b", "2")
        for url in ("https://user.vocus.cc/collection", item["url"]+"?tag=foo"):
            self.assertFalse(self.batch(dict(item, url=url))["matches"])
        result, = self.batch(item)["matches"]
        self.assertEqual(result["entry"], "https://vocus.cc/")
        for fragment in ("攝影", "/collection", "/user/", "/article/"):
            self.assertNotIn(fragment, "\n".join(self.db.iterdump()))

    def test_reviewed_wiki_guide_is_not_a_creator_tool(self):
        item = doc("Tag pages list all posts tagged. All users can both apply, create, and vote tags. "
                   "All new tags are reviewed by the LessWrong team.",
                   sitewide_tags._WIKI_GUIDE, "Wiki-Tag FAQ")
        self.assertFalse(self.batch(dict(item, url=item["url"]+"-copy"))["matches"])
        self.assertFalse(self.batch(dict(item, content=AUTHOR+PUBLIC))["matches"])
        result, = self.batch(item)["matches"]
        self.assertFalse(result["entry"])
        self.assertIn("審查", result["step"])

    def test_ignore_bad_routes_and_never_guess_new_entry_or_publish_link(self):
        with self.assertRaisesRegex(ValueError, "沒有可用"):
            self.batch(doc(AUTHOR + PUBLIC, "http://help.creators.org/article"))
        for url in [GUIDE + "?tag=foo", GUIDE + "#x",
                    "https://help.creators.org/tags/private", "https://help.creators.org/t/forum-post",
                    "https://creators.org/quotes/tag/test", "https://user.creators.org/guide"]:
            self.assertFalse(self.batch(doc(AUTHOR + PUBLIC, url))["matches"], url)
        for url in [STUDIO + "?tag=foo", "https://other.org/studio", "https://user.creators.org/studio",
                    "https://creators.org/tags/new", "https://creators.org/redirect", "https://creators.org/publish"]:
            site, = self.batch(doc(AUTHOR + PUBLIC + f"[My workspace]({url})"))["shortlist"]
            self.assertFalse(site["entry"])
            self.assertNotIn(url, "\n".join(self.db.iterdump()))

    def test_gr_readonly_always_and_verified_guide_not_just_host(self):
        inputs = [doc(AUTHOR + PUBLIC, "https://help.goodreads.com/articles/quotes"),
                  doc(AUTHOR, "https://help.instagram.com/88888")]
        for top in (100, 10000):
            info = tv.overview(None, self.store, tv.SITEWIDE, top)
            self.assertEqual([i["name"] for i in info["retained"]], ["Goodreads"])
            self.assertEqual(info["retained"][0]["entry"], "https://www.goodreads.com/quotes")
        self.assertFalse(self.batch(*inputs)["matches"])
        self.assertFalse(self.batch(doc("Tag usage", "https://help.instagram.com/351460621611097"))["matches"])
        result = self.batch(doc("Add tags to your public photos.", sitewide_tags.FLICKR_GUIDE))
        self.assertEqual(result["matches"][0]["entry"], sitewide_tags.FLICKR_UPLOAD)
        self.assertEqual(result["matches"][0]["evidence"], "official_match")
        self.assertFalse(result["shortlist"])
        self.assertNotIn("goodreads.com/quotes", "\n".join(self.db.iterdump()))

    def test_previous_best_revoked_on_restriction(self):
        self.batch(doc(AUTHOR + PUBLIC))
        self.assertEqual(len(self.batch(doc(AUTHOR))["history"]), 1)
        self.assertEqual(len(self.batch(doc("Tags in a private workspace are private."))["history"]), 1)
        result = self.batch(doc("Only administrators can add tags."))
        self.assertFalse(result["history"])
        self.assertFalse(result["shortlist"])
