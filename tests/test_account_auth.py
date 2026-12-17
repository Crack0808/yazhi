"""以模擬連線驗證帳號授權協定，不連線至任何發布服務。"""
import json
import unittest
from unittest.mock import patch

from serpwatch import account_auth

HOOK = "https://publish.example:8443/api/帳號?key=private%2Fid"
TOKEN = "secret-token%20with/symbol"
CHANNEL = {"endpoint": HOOK, "token": TOKEN}
ACCOUNT = {"id": 9, "client_id": "brand", "platform": "vocus", "external_id": "作者-7", "alias": "不傳送"}
CONNECTED = {"status": "connected", "external_id": "作者-7", "identity": "編輯部"}
REQUIRED = {"status": "login_required", "external_id": "作者-7",
            "login_url": "https://publish.example:8443/auth/authorize?state=one"}


class AccountAuthTests(unittest.TestCase):
    def setUp(self):
        self.https = self.mock_connection("HTTPSConnection")
        self.http = self.mock_connection("HTTPConnection")
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value

    def mock_connection(self, name):
        mock = patch.object(account_auth.http.client, name)
        self.addCleanup(mock.stop)
        return mock.start()

    def verify(self, reply, status=200, channel=CHANNEL):
        self.response.status = status
        self.response.read.return_value = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        return account_auth.connect(channel, ACCOUNT)

    def test_connect_sends_only_account_reference_and_request_id(self):
        self.assertEqual(self.verify(CONNECTED), ("編輯部", ""))
        self.https.assert_called_once_with("publish.example", 8443, timeout=10)
        self.conn.request.assert_called_once()
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/api/%E5%B8%B3%E8%99%9F?key=private%2Fid"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
        rid = kwargs["headers"]["Idempotency-Key"]
        self.assertTrue(rid)
        self.assertEqual(json.loads(kwargs["body"]), {
            "event": "account.connect", "request_id": rid, "client_id": "brand",
            "account_id": 9, "platform": "vocus", "external_id": "作者-7",
        })
        self.response.read.assert_called_once_with(16385)
        self.conn.close.assert_called_once()
        self.verify(CONNECTED)
        self.assertNotEqual(rid, self.conn.request.call_args.kwargs["headers"]["Idempotency-Key"])

    def test_authorization_link_is_not_a_verified_account(self):
        self.assertEqual(self.verify(REQUIRED), ("", REQUIRED["login_url"]))
        url = "https://PUBLISH.example:443/login"
        self.assertEqual(self.verify(dict(REQUIRED, login_url=url),
                                     channel={"endpoint": "https://publish.example/hook"}), ("", url))
        self.assertNotIn("Authorization", self.conn.request.call_args.kwargs["headers"])

    def test_unicode_redirect_becomes_ascii_without_reencoding_signed_parameters(self):
        login = "https://publish.example:8443/授權?帳號=編輯部&state=a%2Fb+2&state=3"
        expected = ("https://publish.example:8443/%E6%8E%88%E6%AC%8A?"
                    "%E5%B8%B3%E8%99%9F=%E7%B7%A8%E8%BC%AF%E9%83%A8&state=a%2Fb+2&state=3")
        self.assertEqual(self.verify(dict(REQUIRED, login_url=login)), ("", expected))
        self.assertEqual(self.verify(dict(REQUIRED, login_url=expected)), ("", expected))

    def test_international_domain_uses_idna_and_preserves_nondefault_port(self):
        channel = {"endpoint": "https://例子.測試:9443/hook"}
        reply = dict(REQUIRED, login_url="https://例子.測試:9443/授權")
        self.assertEqual(self.verify(reply, channel=channel),
                         ("", "https://xn--fsqu00a.xn--g6w251d:9443/%E6%8E%88%E6%AC%8A"))
        for bad in ("https://例子.測試/授權", "https://其他.測試:9443/授權"):
            with self.assertRaises(ValueError):
                self.verify(dict(REQUIRED, login_url=bad), channel=channel)

    def test_encoded_redirect_still_enforces_size_and_hides_endpoint(self):
        for bad in ("https://publish.example:8443/" + "帳" * 500,
                    "https://publish.example:8443/api/%E5%B8%B3%E8%99%9F?key=private%2Fid"):
            with self.assertRaises(ValueError):
                self.verify(dict(REQUIRED, login_url=bad))

    def test_http_login_only_for_same_local_origin(self):
        self.response = self.http.return_value.getresponse.return_value.__enter__.return_value
        channel = {"endpoint": "http://[::1]:8800/run"}
        login = "http://[::1]:8800/authorize"
        self.assertEqual(self.verify(dict(REQUIRED, login_url=login), channel=channel), ("", login))
        self.http.assert_called_once_with("::1", 8800, timeout=10)
        for url in ("http://[::1]/login", "http://127.0.0.1:8800/login", "https://[::1]:8800/login"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.verify(dict(REQUIRED, login_url=url), channel=channel)

    def test_enforce_receipt_matches_for_both_states(self):
        for reply in (CONNECTED, REQUIRED):
            missing = reply.copy()
            del missing["external_id"]
            for change in ({"request_id": "other"}, {"client_id": "other"}, {"platform": "other"},
                           {"account_id": 10}, {"account_id": 9.0}, {"external_id": "作者-8"}, {"success": False}):
                with self.subTest(reply=reply, change=change), self.assertRaises(ValueError):
                    self.verify(dict(reply, **change))
            with self.assertRaises(ValueError):
                self.verify(missing)

    def test_reject_ambiguous_unsafe_and_missing_results(self):
        for value in (None, False, "", "  ", "a\nb", "a\u202eb", "\udfff", "<b>名稱</b>",
                      HOOK, TOKEN, "x" * 129):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.verify(dict(CONNECTED, identity=value))
        for reply in ({}, [], b"\xff", b"{", b" " * 16384 + b"{}", dict(CONNECTED, status="success"),
                      dict(CONNECTED, login_url=REQUIRED["login_url"]), dict(REQUIRED, identity="名稱"),
                      dict(REQUIRED, status="failed"), {"status": "connected", "external_id": "作者-7"}):
            with self.assertRaises(ValueError):
                self.verify(reply)

    def test_reject_other_origin_invalid_and_credential_urls(self):
        for url in ("http://publish.example:8443/login", "https://publish.example/login",
                    "https://publish.example:8443@evil.example/login", "https://publish.example.evil:8443/",
                    "https://user:pass@publish.example:8443/", "https://publish.example:8443/x#secret",
                    "javascript:void(0)", "//publish.example:8443/login", HOOK, None, 42,
                    REQUIRED["login_url"] + TOKEN, REQUIRED["login_url"] + "secret-token%2520with%2Fsymbol",
                    REQUIRED["login_url"] + "x" * 4096):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.verify(dict(REQUIRED, login_url=url))

    def test_no_redirect_retry_or_error_details(self):
        private = TOKEN + HOOK + "遠端私密內容"
        for code in (301, 302, 307, 308, 400, 401, 403, 404, 500):
            self.conn.reset_mock()
            with self.assertRaises(ValueError) as err:
                self.verify(dict(CONNECTED, message=private), code)
            self.conn.request.assert_called_once()
            self.response.read.assert_not_called()
            self.conn.close.assert_called_once()
            self.assertNotIn(TOKEN, str(err.exception))
            self.assertNotIn("遠端私密內容", str(err.exception))
        for error in (TimeoutError(private), OSError(private), account_auth.http.client.HTTPException(private)):
            self.conn.reset_mock()
            self.conn.getresponse.side_effect = error
            with self.assertRaises(ValueError) as err:
                self.verify(CONNECTED)
            self.conn.request.assert_called_once()
            self.conn.close.assert_called_once()
            for secret in (HOOK, TOKEN, "遠端私密內容"):
                self.assertNotIn(secret, str(err.exception))

    def test_invalid_configuration_does_not_make_a_request(self):
        for channel in ({}, {"endpoint": "http://publish.example/run"}, dict(CHANNEL, token="x\r\ny")):
            with self.assertRaises(ValueError):
                account_auth.connect(channel, ACCOUNT)
        for account in ({}, dict(ACCOUNT, external_id=""), dict(ACCOUNT, id=True), dict(ACCOUNT, platform=[])):
            with self.assertRaises(ValueError):
                account_auth.connect(CHANNEL, account)
        self.http.assert_not_called()
        self.https.assert_not_called()
