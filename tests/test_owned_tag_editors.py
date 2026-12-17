import unittest
from pathlib import Path
from unittest.mock import patch

from serpwatch.domain_content import SCHEMA
from serpwatch.owned_tag_editors import sites
from serpwatch.store import Store


class OwnedTagEditorsTests(unittest.TestCase):
    def setUp(self):
        self.conn = Store(Path(":memory:")).conn
        self.addCleanup(self.conn.close)

    def add_sites(self, rows):
        self.conn.executescript(SCHEMA)
        self.conn.executemany(
            """INSERT INTO content_sites(client_id, site, connected, identity, profile)
               VALUES (?, ?, ?, 'private identity', 'private profile')""", rows)
        self.conn.execute("PRAGMA query_only = ON")

    def test_plain_store_without_content_tables(self):
        self.conn.execute("PRAGMA query_only = ON")
        self.assertEqual(sites(self.conn, "one"), [])

    def test_only_connected_sites_of_this_client_and_no_network(self):
        base = "https://blog.example/team/notes"
        self.add_sites([
            ("one", base, 1),
            ("one", "https://old.example", 0),
            ("two", "https://blog.example/other", 1),
        ])
        with patch("socket.getaddrinfo") as lookup, patch("serpwatch.domain_wp._request") as request:
            self.assertEqual(sites(self.conn, "one"), [{
                "name": "blog.example/team/notes",
                "site": base,
                "editor": base + "/wp-admin/post-new.php",
                "manage": base + "/wp-admin/edit-tags.php?taxonomy=post_tag",
            }])
            self.assertEqual(sites(self.conn, "unknown"), [])
            lookup.assert_not_called()
            request.assert_not_called()

    def test_skip_unsafe_or_noncanonical_records(self):
        invalid = [
            "javascript:alert(1)", "http://blog.example", "https://user:secret@blog.example",
            "https://127.0.0.1", "https://blog.example/%2e%2e", "https://blog.example?a=b",
            "https://blog.example/#fragment", "https://Blog.Example:443/",
        ]
        self.add_sites([("one", url, 1) for url in invalid + ["https://safe.example"]])
        self.assertEqual([row["name"] for row in sites(self.conn, "one")], ["safe.example"])
