"""只模擬 Wikidata 回應，不訪問任何候選官網。"""
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from serpwatch import host_directory as directory


def row(qid="Q1", site="https://www.BUILDER.org/tools", label="Builder", lang="en"):
    return {
        "item": {"type": "uri", "value": "http://www.wikidata.org/entity/" + qid},
        "site": {"type": "uri", "value": site},
        "label": {"type": "literal", "xml:lang": lang, "value": label},
    }


class HostDirectoryTests(unittest.TestCase):
    def setUp(self):
        stub = patch("http.client.HTTPSConnection")
        self.https = stub.start()
        self.addCleanup(stub.stop)
        self.conn = self.https.return_value
        self.reply = self.conn.getresponse.return_value
        self.reply.status = 200

    def response(self, *rows):
        self.reply.read.return_value = json.dumps({"results": {"bindings": rows}}).encode()
        return directory.discover()

    def test_fixed_query_no_auth_no_secondary_connections(self):
        self.assertEqual(self.response(row()), [{"id": "Q1", "name": "Builder", "domain": "builder.org"}])
        self.https.assert_called_once_with("query.wikidata.org", timeout=10)
        self.conn.request.assert_called_once()
        method, target = self.conn.request.call_args.args
        self.assertEqual((method, urlsplit(target).path), ("GET", "/sparql"))
        params = parse_qs(urlsplit(target).query)
        self.assertEqual(set(params), {"query", "format"})
        self.assertEqual(params["format"], ["json"])
        for fragment in ("wdt:P31 wd:Q1625990", "wdt:P856", "rdfs:label", "LIMIT 400"):
            self.assertIn(fragment, params["query"][0])
        options = self.conn.request.call_args.kwargs
        self.assertIsNone(options["body"])
        self.assertEqual(set(options["headers"]), {"Accept", "User-Agent"})
        self.reply.read.assert_called_once_with(1048577)
        self.conn.close.assert_called_once()

    def test_prefer_localized_label_strip_www_and_deduplicate(self):
        rows = [row(), row("Q2", label="Duplicate"), row("Q1", label="建站工具", lang="zh-tw"),
                row("Q1", label="建站", lang="zh"), row("Q1", label="建站工具", lang="zh-hant"),
                row("Q3", site="https://www.例子.台灣./", label="Ａ站"),
                row("Q4", site="http://other.net", label="Alpha"),
                row("Q4", site="https://tool.org", label="Alpha")]
        expected = [{"id": "Q4", "name": "Alpha", "domain": "tool.org"},
                    {"id": "Q1", "name": "建站工具", "domain": "builder.org"},
                    {"id": "Q3", "name": "Ａ站", "domain": "xn--fsqu00a.xn--kpry57d"}]
        self.assertEqual(self.response(*rows), expected)
        self.assertEqual(self.response(*reversed(rows)), expected)

    def test_unsafe_uri_and_non_public_hosts_filtered(self):
        invalid = ["//unsafe.org", "javascript:alert(1)", "ftp://a.net", "https://foo.internal",
                   "https://x.localhost", "https://www.localhost", "https://localhost", "https://[::1]",
                   "https://[v1.a.com]", "https://127.0.0.1", "http://192.168.0.1", "http://169.254.169.254/",
                   "https://127.1", "https://0x7f.0x1", "http://3232235521", "https://bad..org",
                   "https://secret@foo.net", "https://foo.net:444", "https://foo.net/?secret",
                   "https://a.org#frag", "https://a.test", "https://a.invalid", "https://bad\\foo.net",
                   "https://s p.org", "https://bad\n.net", "https://a.org/" + "a" * 2048, None, {}]
        self.assertEqual(self.response(row(), *(row("Q2", site=s) for s in invalid)),
                         [{"id": "Q1", "name": "Builder", "domain": "builder.org"}])

    def test_reject_invalid_id_label_type_and_language(self):
        items = [row("Q2", site="https://two.org", label=t)
                 for t in ("", "bad\nlabel", "x\u202ey", "A<script>", "http://x.org", "x"*101, [], None)]
        items.extend(row(q, site="https://two.org") for q in ("", "Q0", "Q1/", "Q1?x", "P3", "q2", "Q２"))
        items.extend([{}, [], None, row("Q2", site="https://two.org", lang="ja"),
                      dict(row("Q2", site="https://two.org"), item={"type": "uri", "value": "https://evil.org/entity/Q2"}),
                      dict(row("Q2", site="https://two.org"), label={"type": "uri", "xml:lang": "en", "value": "Bad"})])
        self.assertEqual(self.response(row(), *items), [{"id": "Q1", "name": "Builder", "domain": "builder.org"}])

    def test_limits_and_bad_responses(self):
        self.assertEqual(len(self.response(*(row(f"Q{i}", f"https://tool{i}.org") for i in range(1, 110)))), 100)
        with self.assertRaisesRegex(ValueError, "格式"):
            self.response(*([row()] * 401))
        with self.assertRaisesRegex(ValueError, "有效"):
            self.response()
        for data in [b"x" * 1048577, b"{}", b"[]", b"not JSON", b'{"results":{"bindings":"secret"}}']:
            self.reply.read.return_value = data
            with self.assertRaisesRegex(ValueError, "Wikidata") as exc:
                directory.discover()
            self.assertNotIn("secret", str(exc.exception))

    def test_no_redirect_retry_or_raw_error(self):
        for code in (302, 403, 429, 500):
            self.reply.status = code
            self.reply.read.return_value = b'{"message":"secret"}'
            with self.assertRaisesRegex(ValueError, "限制" if code == 429 else "無法") as exc:
                directory.discover()
            self.assertNotIn("secret", str(exc.exception))
        self.conn.request.side_effect = TimeoutError("secret")
        with self.assertRaisesRegex(ValueError, "Wikidata") as exc:
            directory.discover()
        self.assertNotIn("secret", str(exc.exception))
        self.assertEqual(self.https.call_count, 5)
