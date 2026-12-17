"""只測試標籤教學的辨識，不連線、不使用工作台資料。"""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from serpwatch import host_tavily as tv, tag_guides as tags
from serpwatch.store import Store


AUTHOR = "Add tags to your own posts in the editor."
PUBLIC = "A public tag page lists all public posts with that tag."


def item(url, text=AUTHOR + " " + PUBLIC, title="Tagging your posts"):
    return dict(url=url, title=title, content=text)


class TagGuidesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "tags.db")
        self.addCleanup(self.store.conn.close)
        self.ranks = {"board.org": {"rank": 501, "subnets": 400}}
        lookup = patch("serpwatch.host_reference.lookup", return_value={"updated": "2026-01-01", "ranks": self.ranks})
        lookup.start()
        self.addCleanup(lookup.stop)

    def run_batch(self, *docs):
        with patch.object(tv, "request", return_value=({"results": list(docs)}, {})):
            batch = tv.search(None, tv.TAGS, keyless=True)
        tv.save(self.store, tv.TAGS, batch)
        return tv.overview(None, self.store, tv.TAGS)

    def test_no_dynamic_or_user_routes_or_unsafe_links(self):
        for bad in ("https://board.org/tags/word", "https://board.org/quotes/tag/word",
                    "https://help.board.org/articles/tag/word", "https://support.board.org/search",
                    "https://help.board.org/redirect", "https://help.board.org/users/1",
                    "https://board.org/help/community/article", "https://board.org/blog/guide",
                    "https://user.board.org/help/tags", "https://help.board.org.wrong.org/guide",
                    "https://help.board.org/guide%2ftag%2ffoo", "https://user.tumblr.com/knowledge-base/guide",
                    "https://alice.zendesk.com/hc/guide", "https://127.0.0.1/help/guide",
                    "https://help.board.org/guide?redirect=foo", "https://help.board.org/guide#token"):
            with self.subTest(bad=bad):
                self.assertFalse(tags.owner(bad))
        self.assertEqual(tags.owner("https://help.tumblr.com/knowledge-base/tagging-your-posts"), "tumblr.com")
        self.assertEqual(tags.owner("https://www.facebook.com/help/instagram/42"), "instagram.com")
        self.assertEqual(tags.owner("https://www.facebook.com/help/42"), "facebook.com")

    def test_only_public_content_and_same_service_docs(self):
        url = "https://help.board.org/guide"
        for doc in (item(url, AUTHOR), item(url, PUBLIC), item(url, AUTHOR + " See all posts by tag."),
                    item(url, AUTHOR + " Only administrators can view the public tag page."),
                    item(url, AUTHOR + " No public tag page is available."),
                    item(url, AUTHOR + PUBLIC + " Only visible to you."),
                    item(url, AUTHOR + PUBLIC + " tvly-never-save-this"),
                    item(url, title="Search results")):
            with self.subTest(text=doc["content"][:48]):
                report = self.run_batch(doc)
                self.assertEqual(report["shortlist"], [])
                self.assertFalse(report["candidates"])
        self.assertFalse(self.run_batch(item(url, AUTHOR), item("https://help.other.org/start", PUBLIC))["matches"])

    def test_history_and_rank_cutoff_are_isolated_deduplicated_and_revalidated(self):
        guide = "https://help.board.org/tagging-posts"
        result = self.run_batch(item(guide + "?source=never-store"), item(guide))
        current, = result["shortlist"]
        self.assertEqual((current["kind"], current["entry"], current["guide"]), ("page", guide, guide))
        self.assertNotIn("never-store", "\n".join(self.store.conn.iterdump()))
        self.assertNotIn("board.org", str(tv.overview(None, self.store, "mixed")))
        self.assertEqual(tv.exclusions(self.store, tv.TAGS), ["board.org"])
        self.assertEqual(tv.exclusions(self.store, "mixed"), [])
        self.assertFalse(tv.overview(None, self.store, tv.TAGS, 100)["shortlist"])
        report = self.run_batch(item("https://board.org/news/news-item"))
        self.assertFalse(report["matches"])
        self.assertEqual(report["history"][0]["entry"], guide)
        with self.store.conn:
            self.store.conn.execute("UPDATE tag_guides SET public_guide='https://board.org/tags/example'")
        self.assertFalse(tv.overview(None, self.store, tv.TAGS)["history"])

    def test_format_distinguishes_hashtag_feed_tag_search_and_content_pages(self):
        for text, kind in (
                ("Add tags to your posts. They are visible in global tag searches.", "search"),
                ("Add hashtags to your public posts to include them in the hashtag feed.", "feed"),
                ("Use hashtags in public posts. Anyone can see other posts with the same hashtag.", "related"),
                ("在你的公開貼文加上主題標籤，文章會出現在對應的標籤頁面。", "page")):
            doc = item("https://board.org/help/organizing-content", text, "Tagging public posts 標籤")
            site, = self.run_batch(doc)["shortlist"]
            self.assertEqual(site["kind"], kind)

    def test_failed_write_does_not_replace_old_results(self):
        before = self.run_batch(item("https://help.board.org/guide"))
        self.store.conn.execute("""CREATE TRIGGER no_updates BEFORE UPDATE ON tag_guides
            BEGIN SELECT RAISE(FAIL, 'offline test'); END""")
        with self.assertRaises(sqlite3.Error):
            self.run_batch(item("https://help.other.org/guide"))
        self.assertEqual(before, tv.overview(None, self.store, tv.TAGS))
