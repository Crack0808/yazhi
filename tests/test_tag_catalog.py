"""公開目錄只取實際的站內索引連結，離線測試。"""
from unittest.mock import patch

from serpwatch import host_tavily, tag_catalog
from test_core import Base


TAGS = "[Art](/tags/art) [Books](/tags/books) [Fiction](/tags/fiction)"
INDEX = "https://www.books.org/tags"


def page(url=INDEX, title="Browse tags", raw_content=TAGS, **kwargs):
    return dict(url=url, title=title, raw_content=raw_content, **kwargs)


class TagCatalogTests(Base):
    def collect(self, *items):
        scan = tag_catalog.TagCatalog()
        host_tavily._collect({}, scan, items, None)
        return [value for value in scan.providers.values() if value]

    def test_accept_only_explicit_directory_homepage(self):
        for path in ("/tags", "/tags/", "/zh-TW/標籤", "/photos/tags", "/popular-tags.html"):
            url = "https://www.books.org" + path
            self.assertEqual(self.collect(page(url)), [(url, "Browse tags", "tags")])
        for url in (INDEX + "/art", INDEX + "/{tag}", INDEX + "?tag=art", INDEX + "#art",
                    INDEX + "/%2e%2e", INDEX + "%2Ffoo", INDEX + "/../tags", INDEX + "//",
                    "https://author.books.org/tags", "https://www.books.org/users/name/tags",
                    "https://help.books.org/tags", "https://books.org/search/tags",
                    "https://books.org/auth/tags", "https://other.org@books.org/tags",
                    "https://127.0.0.1/tags", "https://story.github.io/tags", "http://books.org/tags"):
            with self.subTest(url=url):
                self.assertFalse(tag_catalog.directory_kind(url))
                self.assertFalse(self.collect(page(url)))

    def test_needs_directory_evidence_and_clean_title(self):
        for title in ("How do I add tags", "Adding tags to your posts", "如何新增標籤", "Tags tutorial",
                      "Tags at /tags/fiction", "Tags {tag}", "Tags · tvly-secret", "Tags · key=private",
                      "Sign in to browse tags", "Tags <script>", "New posts"):
            self.assertFalse(self.collect(page(title=title)), title)
        for body in ("", "popular tags", TAGS.replace("/fiction", "/books"),
                     TAGS.replace("Fiction", "Art"), TAGS.replace("/tags/", "https://other.org/tags/"),
                     "[A](/users/a/tags/same) [B](/users/b/tags/same) [C](/users/c/tags/same)",
                     TAGS.replace("art)", "art?q=test)"), TAGS.replace("/tags/", "/topics/"),
                     TAGS + " tvly-secret"):
            self.assertFalse(self.collect(page(raw_content=body)), body)

    def test_cloud_metadata_needs_matching_route_and_title(self):
        cloud = "https://books.org/explore/tagcloud"
        result = page(cloud, "Explore Tag Cloud", None, content="Books online")
        self.assertEqual(self.collect(result), [(cloud, "Explore Tag Cloud", "tags")])
        self.assertFalse(self.collect(dict(result, url=INDEX), dict(result, title="Tags"),
                                      dict(result, title="How to use the tag cloud")))

    def test_evidence_from_first_party_navigation_only(self):
        source = "https://www.books.org/reading"
        nav = "[Trending](/tags) [Tags](/tags) [Art](/tags/art)"
        self.assertFalse(self.collect(page(source, "Reading", "[Trending](/tags) [Tags](/tags)")))
        self.assertEqual(self.collect(page(source, "Reading", nav)), [(INDEX, "站內導覽 · Tags", "tags")])
        for dest in ("//other.org/tags", "https://editor.books.org/tags", "http://www.books.org/tags",
                     "/tags?lookup=x", "/tags/fiction", "/tags#books", "/tags/%s", "/search/tags"):
            self.assertFalse(self.collect(page(source, "Reading", nav.replace("/tags", dest))), dest)
        self.assertFalse(self.collect(page(source, "Reading", "[Tags](/tags)")))
        self.assertFalse(self.collect(page(INDEX + "/art", "Art tags", TAGS)))
        topics = "[All Topics](/topics) [Science](/topics/science) [Art](/topics/art)"
        self.assertEqual(self.collect(page(source, "Reading", topics)),
                         [("https://www.books.org/topics", "站內導覽 · All Topics", "topics")])
        self.assertFalse(self.collect(page(source, "Reading", topics.replace("/topics/art", "/topics/science"))))
        self.assertEqual(self.collect(page(source, "Reading", topics), page(), page()),
                         [(INDEX, "Browse tags", "tags")])

    def test_only_directory_persisted_and_rechecked_on_read(self):
        db = self.store.conn
        with patch("serpwatch.host_tavily.request", return_value=({"results": [
                page(), page("https://newsite.org/tags/private", "Private tags"),
                page("https://blog.books.org/tags", "Blog tags")]}, {})):
            result = host_tavily.search(self.cfg, "catalog", keyless=True)
        host_tavily.save(self.store, "catalog", result)
        self.assertTrue(host_tavily.recent(self.store, "catalog"))
        self.assertFalse(host_tavily.recent(self.store, "tags"))
        self.assertEqual(host_tavily.next_offset(self.store, "catalog"), 1)
        self.assertEqual(host_tavily.next_offset(self.store, "tags"), 0)
        with patch("serpwatch.host_reference.lookup", return_value={
                "updated": "today", "ranks": {"books.org": {"rank": 60, "subnets": 20}}}):
            info = host_tavily.overview(self.cfg, self.store, "catalog")
        self.assertEqual([s["entry"] for s in info["shortlist"]], [INDEX])
        self.assertEqual(len(info["matches"]), 2)
        self.assertIsNone(info["matches"][1]["rank"])
        for word in ("/tags/private", "/tags/fiction", "Private tags"):
            self.assertNotIn(word, "\n".join(db.iterdump()))
        db.execute("UPDATE tag_catalogs SET entry='https://other.org/tags' WHERE domain='books.org'")
        db.execute("UPDATE tag_catalogs SET title='Tags {tag}' WHERE domain='blog.books.org'")
        self.assertFalse(list(tag_catalog.sites(db)))
        self.assertFalse(host_tavily.exclusions(self.store, "catalog"))
