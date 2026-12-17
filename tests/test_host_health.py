"""自有頁面檢查只使用暫存客戶與模擬的網路。"""
from io import BytesIO
import socket
import ssl
from unittest.mock import patch

from serpwatch import host_health as health
from serpwatch.web import App
from test_core import Base


URL = "https://sites.google.com/view/brand/說明/"


class HostHealthTests(Base):
    def setUp(self):
        super().setUp()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.task_id = self.app.planner.add(self.client, "new", "自有頁面", url=URL)
        self.task = self.app.planner.get(self.task_id)

    def test_only_exact_owned_tracked_task_in_current_client(self):
        self.assertTrue(health.eligible(self.client, self.task))
        manual = dict(self.client, task_owned_urls=[], labels={URL: "owned"})
        self.assertTrue(health.eligible(manual, self.task))
        for client in (dict(manual, labels={}), dict(manual, labels={URL+"other": "owned"}),
                       dict(self.client, labels={URL: "negative"}), dict(self.client, id="other")):
            self.assertFalse(health.eligible(client, self.task))
        for change in (dict(tracking=0), dict(status="dropped"), dict(kind="boost"), dict(url="")):
            self.assertFalse(health.eligible(self.client, dict(self.task, **change)))
        with patch.object(socket, "getaddrinfo") as lookup:
            for client_id, task_id in (("other", self.task_id), ("t", True), ("t", 2**63), ("t", 999)):
                with self.assertRaises(ValueError):
                    health.check(self.app, client_id, task_id)
            lookup.assert_not_called()

    def test_rejects_other_sites_or_ambiguous_links_before_connecting(self):
        for site in ("https://example.org/site", "https://sites.google.com/", "http://brand.wordpress.com/",
                     "https://sites.google.com.invalid/view/brand", "https://brand.wordpress.com:8443/",
                     URL + "?token=secret", URL + "#secret", URL + "%2e%2e/login", URL + ";token=secret",
                     "https://user:secret@sites.google.com/view/brand", "https://127.0.0.1/"):
            with self.subTest(site=site):
                self.assertFalse(health.eligible(dict(self.client, labels={site: "owned"}),
                                                 dict(self.task, url=site)))

    def test_owned_patterns_must_specify_a_particular_site_and_respect_manual_labels(self):
        client = dict(self.client, task_owned_urls=[], labels={})
        for url, own, other in (
            (URL, "sites.google.com/view/brand", ["sites.google.com", "sites.google.com/view",
                                                  "sites.google.com/view/bran", "google.com"]),
            ("https://brand.wordpress.com/info", "https://brand.wordpress.com",
             ["wordpress.com", "https://others.wordpress.com", "https://brand.wordpress.com/info/team"]),
            ("https://team.wixsite.com/brand/page", "team.wixsite.com/brand",
             ["team.wixsite.com", "wixsite.com", "team.wixsite.com/another"]),
        ):
            task = dict(self.task, url=url)
            with self.subTest(url=url):
                self.assertFalse(health.eligible(dict(client, owned_domains=other), task))
                selected = dict(client, owned_domains=[own])
                self.assertTrue(health.eligible(selected, task))
                selected["labels"] = {url.replace("https://", "http://").rstrip("/"): "neutral"}
                self.assertFalse(health.eligible(selected, task))

    def test_block_mixed_private_and_public_dns(self):
        def result(ip):
            return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))

        with patch.object(socket, "getaddrinfo", return_value=[result("1.1.1.1"), result("10.0.0.1")]), \
                patch.object(socket, "socket") as tcp:
            self.assertIn("無法確認", health.check(self.app, "t", self.task_id))
            tcp.assert_not_called()

    def test_https_head_pins_public_address_and_does_not_follow_redirect(self):
        target = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("1.1.1.1", 443))
        response = b"HTTP/1.1 302 Found\r\nLocation: https://other.example/secret\r\n\r\n"
        with patch.object(socket, "getaddrinfo", return_value=[target]) as lookup, \
                patch.object(socket, "socket") as tcp, patch.object(ssl.SSLContext, "wrap_socket") as tls:
            tls.return_value.makefile.return_value = BytesIO(response)
            message = health.check(self.app, "t", self.task_id)
            self.assertIn("未跟隨", message)
            self.assertNotIn("secret", message)
            lookup.assert_called_once_with("sites.google.com", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
            tcp.return_value.connect.assert_called_once_with(("1.1.1.1", 443))
            tls.assert_called_once_with(tcp.return_value, server_hostname="sites.google.com")
            tls.return_value.sendall.assert_called_once()
            headers = tls.return_value.sendall.call_args.args[0]
            self.assertIn(b"HEAD /view/brand/%E8%AA%AA%E6%98%8E/ HTTP/1.1", headers)
            self.assertNotIn(b"Cookie", headers)
            self.assertNotIn(b"Authorization", headers)

    def test_distinguishes_statuses_and_never_surfaces_external_messages(self):
        with patch.object(health.http.client, "HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value.__enter__.return_value
            for code, text in ((200, "有回應"), (204, "無內容"), (403, "拒絕"), (404, "找不到"),
                               (405, "HEAD"), (410, "不再提供"), (503, "無法確認")):
                response.status = code
                message = health.check(self.app, "t", self.task_id)
                self.assertIn(str(code), message)
                self.assertIn(text, message)
                self.assertNotIn("收錄", message)
            response.read.assert_not_called()
            conn.return_value.request.side_effect = OSError("secret")
            self.assertNotIn("secret", health.check(self.app, "t", self.task_id))
            conn.return_value.close.assert_called()

    def test_does_not_hold_lock_and_rechecks_after_request(self):
        def changed(url):
            self.assertFalse(self.app.lock._is_owned())
            self.app.planner.update(self.task_id, self.client, {"title": "更新"}, {})
            return "HTTP 200"

        with patch.object(health, "_probe", side_effect=changed), \
                patch.object(self.app, "refresh_config", wraps=self.app.refresh_config) as refresh:
            with self.assertRaisesRegex(ValueError, "任務已變更"):
                health.check(self.app, "t", self.task_id)
            self.assertEqual(refresh.call_count, 2)
