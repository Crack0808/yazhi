"""只使用模擬的 DNS、TCP、TLS 與 WordPress 回應，不連線到實際網站。"""
import base64
from io import BytesIO
import json
import socket
import ssl
import unittest
from unittest.mock import MagicMock, patch

from serpwatch import domain_wp as wp


SITE = "https://site.example/notes"
LOGIN = (SITE, "作者", "abcd efgh ijkl mnop qrst uvwx")
PASSWORD = LOGIN[2].replace(" ", "")
BASIC = base64.b64encode(f"{LOGIN[1]}:{PASSWORD}".encode()).decode()
USER = {"name": "編輯部", "capabilities": {"publish_posts": True}}
POST = {"id": 82, "type": "post", "status": "publish", "link": SITE + "/茶園/", "password": ""}
RECEIPT = {"post_id": 82, "url": POST["link"]}


class AddressTests(unittest.TestCase):
    def test_normalization_is_offline_and_supports_subdirectories(self):
        with patch.object(socket, "getaddrinfo") as lookup:
            self.assertEqual(wp.normalize_site(" HTTPS://Site.Example:443/notes/ "), SITE)
            self.assertEqual(wp.normalize_site("https://site.example/"), "https://site.example")
            name = wp.normalize_site("https://例子.測試/中文/手記/")
            self.assertEqual(name, "https://xn--fsqu00a.xn--g6w251d/%E4%B8%AD%E6%96%87/%E6%89%8B%E8%A8%98")
            self.assertEqual(wp.normalize_site(name), name)
            lookup.assert_not_called()

    def test_invalid_or_private_sites(self):
        for site in (None, "", "example.com", "http://site.example", "https://user:secret@site.example",
                     "https://site.example:8080", SITE + "?a=b", SITE + "#", SITE + "?",
                     SITE + "/a/../b", SITE + "/%2e%2e", SITE + "/%252e%252e", SITE + "/%2Fadmin",
                     SITE + "/%00a", SITE + "\\x", SITE + "/%ff", "https://site.\nexample",
                     "https://localhost", "https://host.local", "https://x.localhost", "https://server",
                     "https://127.0.0.1", "https://10.2.3.4", "https://169.254.169.254", "https://[::1]",
                     "https://[::ffff:127.0.0.1]", "https://127.1", "https://0x7f.0x0.0x0.0x1"):
            with self.subTest(site=site), self.assertRaises(ValueError) as error:
                wp.normalize_site(site)
            self.assertNotIn("secret", str(error.exception))

    def test_private_or_mixed_dns_answers_never_open_a_socket(self):
        with patch.object(socket, "getaddrinfo") as lookup, patch.object(socket, "socket") as connect:
            for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1", "192.168.1.1",
                       "224.0.0.1", "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1",
                       "2002:7f00:1::", "64:ff9b::7f00:1", "ff00::1"):
                lookup.return_value = [_answer("1.1.1.1"), _answer(ip)]
                with self.subTest(ip=ip), self.assertRaisesRegex(ValueError, "公開網路位址"):
                    wp.verify_site(*LOGIN)
            connect.assert_not_called()

    def test_connect_pins_validated_ip_and_preserves_hostname_for_tls_and_host(self):
        raw = json.dumps(USER).encode()
        response = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(raw) + raw
        with patch.object(socket, "getaddrinfo", return_value=[_answer("1.1.1.1")]) as lookup, \
                patch.object(socket, "socket") as tcp, patch.object(ssl.SSLContext, "wrap_socket") as tls:
            tls.return_value.makefile.return_value = BytesIO(response)
            self.assertEqual(wp.verify_site(*LOGIN), USER["name"])
            lookup.assert_called_once_with("site.example", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
            tcp.return_value.connect.assert_called_once_with(("1.1.1.1", 443))
            tls.assert_called_once_with(tcp.return_value, server_hostname="site.example")
            self.assertIn(b"Host: site.example\r\n", tls.return_value.sendall.call_args.args[0])

    def test_connection_fallback_only_before_any_request_is_sent(self):
        targets = [_answer("2606:4700:4700::1111"), _answer("1.1.1.1")]
        first, second = MagicMock(), MagicMock()
        first.connect.side_effect = OSError()
        with patch.object(socket, "getaddrinfo", return_value=targets), \
                patch.object(socket, "socket", side_effect=[first, second]):
            self.assertIs(wp._connect_public(("site.example", 443), 20), second)
            first.close.assert_called_once()
            second.connect.assert_called_once_with(("1.1.1.1", 443))

    def test_ipv6_address_is_not_misparsed_as_a_custom_port(self):
        host = "2606:4700:4700::1111"
        with patch.object(socket, "getaddrinfo", side_effect=OSError()) as lookup:
            with self.assertRaises(ValueError):
                wp.verify_site(f"https://[{host}]/", *LOGIN[1:])
            self.assertEqual(lookup.call_args.args, (host, 443))


def _answer(ip):
    return (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
            "", (ip, 443, 0, 0) if ":" in ip else (ip, 443))


class WordPressTests(unittest.TestCase):
    def setUp(self):
        connection = patch.object(wp.http.client, "HTTPSConnection")
        self.addCleanup(connection.stop)
        self.https = connection.start()
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value

    def reply(self, data, status=200):
        self.response.status = status
        self.response.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()

    def assert_request(self, method, path):
        self.conn.request.assert_called_once()
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args[0], method)
        self.assertEqual(args[1].partition("?")[0], "/notes/wp-json/wp/v2/" + path)
        self.assertNotIn(PASSWORD, args[1])
        self.assertEqual(kwargs["headers"]["Authorization"], "Basic " + BASIC)
        self.conn.close.assert_called_once()
        return kwargs["body"]

    def test_verify_checks_actual_capability(self):
        self.reply(USER)
        self.assertEqual(wp.verify_site(*LOGIN), USER["name"])
        self.assertIsNone(self.assert_request("GET", "users/me"))
        self.assertIn("context=edit", self.conn.request.call_args.args[1])
        for data in ({"name": "作者", "roles": ["administrator"]}, {"name": "名字", "capabilities": []},
                     {**USER, "capabilities": {"publish_posts": False}},
                     {**USER, "capabilities": {"publish_posts": "false"}},
                     {**USER, "name": None}, {**USER, "name": "  "}):
            self.reply(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                wp.verify_site(*LOGIN)

    def test_create_converts_text_without_executing_html_or_shortcodes(self):
        self.reply(POST, 201)
        result = wp.publish_post(*LOGIN, "甲 & <乙>", "一\r\n二\r\n \r\n<script> & [gallery]")
        self.assertEqual(result, RECEIPT)
        raw = self.assert_request("POST", "posts")
        self.assertIn("甲".encode(), raw)
        self.assertEqual(json.loads(raw), {
            "title": "甲 &amp; &lt;乙&gt;", "status": "publish",
            "content": "<p>一<br>二</p>\n\n<p>&lt;script&gt; &amp; &#91;gallery&#93;</p>",
        })

    def test_update_never_creates_a_second_article(self):
        self.reply(POST)
        self.assertEqual(wp.publish_post(*LOGIN, "新標題", "新內文", 82), RECEIPT)
        self.assert_request("POST", "posts/82")
        self.conn.reset_mock()
        self.reply(POST, 404)
        with self.assertRaises(ValueError):
            wp.publish_post(*LOGIN, "新標題", "新內文", 82)
        self.assert_request("POST", "posts/82")

    def test_read_only_verification_supports_plain_permalinks(self):
        url = SITE + "/?p=82"
        self.reply({**POST, "link": url})
        self.assertEqual(wp.read_post(*LOGIN, 82), {"post_id": 82, "url": url})
        self.assertIsNone(self.assert_request("GET", "posts/82"))

    def test_recovery_checks_the_article_before_permitting_updates(self):
        self.reply({**POST, "title": {"raw": "同名"}, "content": {"raw": "<p>別篇文章</p>"}})
        with self.assertRaisesRegex(ValueError, "不符"):
            wp.read_post(*LOGIN, 82, expected=("同名", "這篇文章"))
        self.reply({**POST, "title": {"raw": "同名"}, "content": {"raw": "<p>這篇文章</p>"}})
        self.assertEqual(wp.read_post(*LOGIN, 82, expected=("同名", "這篇文章")), RECEIPT)

    def test_returned_hostname_matches_the_verified_site(self):
        self.reply({**POST, "link": "https://SITE.EXAMPLE:443/notes/index.php/測試/"})
        self.assertEqual(wp.read_post(*LOGIN, 82)["url"], SITE + "/index.php/測試/")

    def test_requires_matching_public_post_and_link(self):
        bad_links = ("https://site.example.evil/notes/article", "https://site.example/notes-old/article",
                     "https://other.example/notes/item", "https://site.example/subsite/other/",
                     "http://site.example/notes/item", "https://site.example:8443/notes/item",
                     "https://user@site.example/notes/item", SITE, SITE + "/", SITE + "/wp-admin/edit.php",
                     SITE + "/wp-json/wp/v2/posts/82", SITE + "/%2e%2e/post", SITE + "/?p=83",
                     SITE + "/?p=82&preview=true", SITE + "/abc/#preview", SITE + "/%ZZ", None, 22)
        invalid = [{"link": link} for link in bad_links] + [
            {"id": True}, {"id": 83}, {"id": "82"}, {"id": -1}, {"id": None}, {"type": "page"},
            {"status": "pending"}, {"status": "private"}, {"status": "draft"}, {"password": "required"},
        ]
        for fields in invalid:
            self.reply({**POST, **fields})
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                wp.read_post(*LOGIN, 82)

    def test_invalid_inputs_never_connect(self):
        for username, password in (("", PASSWORD), ("a:b", PASSWORD), ("作者", "a\nb"), ("作者", "")):
            with self.assertRaises(ValueError):
                wp.verify_site(SITE, username, password)
        for post_id in (None, "", -1, "82", True, 82.0):
            with self.assertRaises(ValueError):
                wp.publish_post(*LOGIN, "標題", "內容", post_id)
        for title, body in ((" ", "內文"), ("標題", ""), ("標題", "\x00"), ("標題", None)):
            with self.assertRaises(ValueError):
                wp.publish_post(*LOGIN, title, body)
        with self.assertRaises(ValueError):
            wp.read_post(*LOGIN, 0)
        self.https.assert_not_called()

    def test_errors_do_not_retry_follow_redirects_or_echo_secrets(self):
        private = f"{PASSWORD} {BASIC} unpublished-content"
        for status in (201, 202, 301, 302, 307, 308, 400, 401, 403, 404, 429, 500):
            self.conn.reset_mock()
            self.reply({"message": private}, status)
            with self.subTest(status=status), self.assertRaises(ValueError) as error:
                wp.publish_post(*LOGIN, "標題", "內文")
            for secret in private.split():
                self.assertNotIn(secret, str(error.exception))
            self.conn.request.assert_called_once()
            self.conn.close.assert_called_once()
        for failure in (OSError, TimeoutError, ValueError, wp.http.client.HTTPException):
            self.conn.reset_mock()
            self.conn.getresponse.side_effect = failure(private)
            with self.assertRaises(ValueError) as error:
                wp.publish_post(*LOGIN, "標題", "內文")
            self.assertNotIn(PASSWORD, str(error.exception))
            self.conn.request.assert_called_once()
            self.conn.close.assert_called_once()

    def test_malformed_oversized_and_credential_echoes_rejected(self):
        for data in (b"", b"invalid", b"\xff", b" " * (wp._LIMIT + 1) + json.dumps(USER).encode(),
                     [], None, {**USER, "name": LOGIN[2]}, {**USER, "name": BASIC}):
            self.reply(data)
            with self.assertRaises(ValueError):
                wp.verify_site(*LOGIN)
        self.response.read.assert_called_with(wp._LIMIT + 1)
        self.reply({**POST, "link": SITE + "/" + PASSWORD})
        with self.assertRaises(ValueError):
            wp.read_post(*LOGIN, 82)
