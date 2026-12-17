"""模擬 HTTP 連線，全程不對外送出發布內容。"""
import json
import unittest
from unittest.mock import patch

from serpwatch import publish_transport as transport

HOOK = "https://publish.example:8443/run/post?key=secret%2Fvalue&site=1"
TOKEN = "example-private-credential"
URL = "https://site.example/posts/1"
PAYLOAD = {"request_id": "job-32", "content": "手寫內容\n第二段", "title": "新文章"}


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.https = self.patch_connection("HTTPSConnection")
        self.http = self.patch_connection("HTTPConnection")
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value

    def patch_connection(self, name):
        mock = patch.object(transport.http.client, name)
        self.addCleanup(mock.stop)
        return mock.start()

    def result(self, code, data):
        self.response.status = code
        self.response.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()
        return transport.deliver(HOOK, TOKEN, PAYLOAD)

    def test_urls(self):
        for url in (HOOK, "https://例子.測試/中文", "http://localhost:8000", "http://127.0.0.1/",
                    "http://[::1]:8800/pub"):
            with self.subTest(url=url):
                self.assertTrue(transport.valid_endpoint(url))
        for url in (URL + "#place", "http://site.example/post", "http://localhost.example/"):
            with self.subTest(url=url):
                self.assertTrue(transport.valid_result_url(url))
                self.assertFalse(transport.valid_endpoint(url))
        for url in ("", "https://", "/path", "ftp://site.example/", "https://example:0", "http://[::1]x:123",
                    "http://[127.0.0.1]", "https://localhost:80000", "https://x:abc", "https://x:1:2",
                    "https://user:password@example.com/", "https://@example.com/", "https://x..example",
                    "https://bad\n.example/post", "https://x/with space", "https://x\\@y/", "https://x/%zz",
                    "https://[unclosed", None, 19, ["x"]):
            with self.subTest(url=url):
                self.assertFalse(transport.valid_endpoint(url))
                self.assertFalse(transport.valid_result_url(url))

    def test_posts_utf8_json_and_idempotency_key_once(self):
        state, url, _ = self.result(201, {"status": "published", "published_url": URL})
        self.assertEqual((state, url), ("published", URL))
        self.https.assert_called_once_with("publish.example", 8443, timeout=15)
        self.conn.request.assert_called_once()
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/run/post?key=secret%2Fvalue&site=1"))
        self.assertIn("手寫內容".encode(), kwargs["body"])
        self.assertEqual(json.loads(kwargs["body"]), PAYLOAD)
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(kwargs["headers"]["Idempotency-Key"], "job-32")
        self.response.read.assert_called_once_with(65537)
        self.conn.close.assert_called_once()

    def test_local_service_no_token(self):
        conn = self.http.return_value
        conn.getresponse.return_value.__enter__.return_value.status = 202
        self.assertEqual(transport.deliver("http://[::1]", "", PAYLOAD)[0], "pending")
        self.http.assert_called_once_with("::1", 80, timeout=15)
        self.assertNotIn("Authorization", conn.request.call_args.kwargs["headers"])
        self.assertEqual(conn.request.call_args.args, ("POST", "/"))

    def test_receipt_states(self):
        for data in ({"url": URL}, {"status": "success", "url": URL}, {"status": "LIVE", "published_url": URL}):
            self.assertEqual(self.result(200, data)[:2], ("published", URL))
        for code, data in ((200, {"status": "failed", "url": URL}), (200, {"status": "error"}),
                           (201, {"success": False, "url": URL}), (400, {}), (403, {}), (422, {})):
            with self.subTest(code=code, data=data):
                self.assertEqual(self.result(code, data)[:2], ("failed", ""))
        for code in (202, 301, 307, 308, 408, 409, 425, 500, 503):
            with self.subTest(code=code):
                self.conn.request.reset_mock()
                self.assertEqual(self.result(code, {"url": URL})[:2], ("pending", ""))
                self.conn.request.assert_called_once()
        for status in ("accepted", "queued", "pending", "processing", "unknown", None, {}):
            self.assertEqual(self.result(200, {"url": URL, "status": status})[:2], ("pending", ""))
        for data in (b"", b"invalid", b"\xff", b" " * 65537 + b"{}", [], None, {}, {"url": HOOK},
                     {"url": "javascript:invalid"}, {"url": URL, "success": "false"},
                     {"url": URL, "request_id": "job-other"}, {"url": URL + "?token=" + TOKEN}):
            self.assertEqual(self.result(200, data)[:2], ("pending", ""))

    def test_network_errors_never_retry_or_echo_secrets(self):
        private = TOKEN + HOOK
        self.assertNotIn(private, repr(self.result(400, {"message": private})))
        self.assertNotIn(private, repr(self.result(200, {"status": "failed", "message": private})))
        for error in (TimeoutError(private), OSError(private), transport.http.client.HTTPException(private)):
            self.conn.reset_mock()
            self.conn.getresponse.side_effect = error
            result = transport.deliver(HOOK, TOKEN, PAYLOAD)
            self.assertEqual(result[:2], ("pending", ""))
            for secret in (TOKEN, HOOK, "secret%2Fvalue"):
                self.assertNotIn(secret, repr(result))
            self.conn.request.assert_called_once()
            self.conn.close.assert_called_once()

    def test_invalid_input_fails_before_delivery(self):
        for endpoint, token, payload in (("http://site.example", TOKEN, PAYLOAD), (HOOK, "bad\ntoken", PAYLOAD),
                                         (HOOK, TOKEN, {}), (HOOK, TOKEN, {"request_id": "bad\r\nfield"}),
                                         (HOOK, TOKEN, dict(PAYLOAD, content=object()))):
            self.assertEqual(transport.deliver(endpoint, token, payload)[:2], ("failed", ""))
        self.http.assert_not_called()
        self.https.assert_not_called()
