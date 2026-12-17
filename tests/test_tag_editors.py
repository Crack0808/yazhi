"""僅使用測試資料驗證官方編輯器的證據、隔離與讀取防護。"""
import unittest
from pathlib import Path
from unittest.mock import patch

from serpwatch import host_tavily as tv, tag_editors
from serpwatch.store import Store

AUTHOR = "Create a new tag on your own blog post."
ARCHIVE = "Your public blog posts automatically appear on a public tag page for each tag on your blog."
EDITOR = "[Write a post](https://journal.org/posts/new)"
HELP = "https://help.journal.org/guide/post-tags"


def doc(text, url=HELP, title="Your post tags"):
    return dict(title=title, url=url, raw_content=text)


class AuthorTagTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(":memory:"))
        self.addCleanup(self.store.conn.close)
        self.conn = self.store.conn
        self.ref = patch("serpwatch.host_reference.lookup", return_value={
            "updated": "today", "ranks": {"journal.org": {"rank": 100, "subnets": 1}}})
        self.ref.start()
        self.addCleanup(self.ref.stop)

    def run_docs(self, *docs):
        with patch.object(tv, "request", return_value=({"results": list(docs)}, {})):
            b = tv.search(None, tv.AUTHORS, keyless=True)
        tv.save(self.store, tv.AUTHORS, b)
        return tv.overview(None, self.store, tv.AUTHORS)

    def test_old_tags_search_feeds_and_nonpublic_tags_are_not_author_pages(self):
        for text in ["Add tags to your posts. " + ARCHIVE, AUTHOR + " See all other public posts with a tag.",
                     AUTHOR + " Public posts automatically appear in a tag feed on your blog.",
                     AUTHOR + " A tag page is automatically created on your blog.",
                     AUTHOR + ARCHIVE + " Only admins can create a tag.",
                     AUTHOR + ARCHIVE + " You cannot create a new tag.", AUTHOR + ARCHIVE + " tvly-do-not-store"]:
            with self.subTest(text=text):
                self.assertFalse(self.run_docs(doc(text + " " + EDITOR))["matches"])
        self.assertNotIn("tvly-", "\n".join(self.conn.iterdump()))

    def test_no_template_no_other_site_no_redirect_no_guessed_editor(self):
        for href in ("", "http://journal.org/posts/new", "https://journal.org/new-post?tag=word",
                     "https://journal.org/posts/new#token", "https://journal.org/tags/new",
                     "https://journal.org/articles/{tag}", "https://other.org/write",
                     "https://journal.org.evil.org/write", "https://user.journal.org/write",
                     "https://journal.org/posts/%2e%2e/write", "https://journal.org/logout",
                     "https://journal.org@other.org/write", "//journal.org/write"):
            with self.subTest(href=href):
                self.assertFalse(self.run_docs(doc(AUTHOR + ARCHIVE + f" [Write a post]({href})"))["matches"])
        self.assertFalse(self.run_docs(doc(AUTHOR + EDITOR), doc(ARCHIVE, "https://help.other.org/guide/post-tags"))["matches"])
        self.assertFalse(self.run_docs(doc(AUTHOR + ARCHIVE + EDITOR, HELP + "?redirect=word"))["matches"])

    def test_chinese_evidence_and_read_validation(self):
        page = doc("你可以為自己的文章新增標籤。你的文章公開後會自動建立標籤頁面。"
                   "[新增文章](/posts/new)", "https://journal.org/help/post-labels", "文章標籤設定")
        self.assertEqual(self.run_docs(page)["shortlist"][0]["entry"], "https://journal.org/posts/new")
        self.assertEqual(tv.exclusions(self.store, tv.AUTHORS), ["journal.org"])
        for topic in (tv.TAGS, tv.CATALOG, tv.MIXED):
            self.assertFalse(tv.exclusions(self.store, topic))
            self.assertFalse(tv.recent(self.store, topic))
        self.conn.execute("UPDATE author_tag_editors SET editor='https://journal.org/tags/keyword'")
        self.assertFalse(list(tag_editors.sites(self.conn)))

    def test_known_platform_requires_exact_source_and_cannot_substitute_urls(self):
        self.assertFalse(self.run_docs(doc("Your tags", "https://support.wix.com.other.org/test"))["matches"])
        hit = self.run_docs(doc("Your tags", "https://support.wix.com/en/article/guide"))
        self.assertEqual([(s["domain"], s["evidence"]) for s in hit["matches"]], [("wix.com", "official_match")])
        self.assertFalse(hit["shortlist"])
        self.conn.execute("UPDATE author_tag_editors SET editor='https://wix.com/write'")
        self.assertFalse(list(tag_editors.sites(self.conn)))
        current = self.run_docs(doc("Only admins can create new tags on your posts.",
                                    "https://support.wix.com/en/article/managing-tags"))
        self.assertFalse(current["matches"])
        self.assertFalse(current["history"])

    def test_official_tags_document_and_unrelated_automation(self):
        page = doc(AUTHOR + ARCHIVE + EDITOR, "https://journal.org/support/posts/tags/")
        self.assertEqual(len(self.run_docs(page)["shortlist"]), 1)
        for href in ("https://journal.org/tags/", "https://help.journal.org/tags/poetry",
                     "https://journal.org/support/tags/poetry"):
            self.assertFalse(self.run_docs(dict(page, url=href))["matches"])
        self.assertFalse(self.run_docs(doc(AUTHOR + " Your blog saves the draft automatically. "
                                          "See a public tag page for examples. " + EDITOR))["matches"])
