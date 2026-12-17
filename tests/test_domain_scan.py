"""離線模擬 IANA 與註冊局回應。"""
import json
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from serpwatch import domain_scan as scan


class DomainNamesTests(unittest.TestCase):
    def test_idna_and_exact_labels(self):
        self.assertEqual(scan.normalize_domain("  WWW.Example.Co.UK. "), "www.example.co.uk")
        self.assertEqual(scan.normalize_domain("例子。測試。"), "xn--fsqu00a.xn--g6w251d")
        longest = ".".join(["a" * 63] * 3 + ["b" * 61])
        self.assertEqual(scan.normalize_domain(longest), longest)
        with self.assertRaises(ValueError):
            scan.normalize_domain(longest + "b")

    def test_reject_urls_ip_and_invalid_names(self):
        for value in (None, 8, [], "", "  ", "com", "localhost", "https://example.com", "//example.com",
                      "example.com/path", "example.com:443", "user@example.com", "example.com?x=2",
                      "example.com#x", "127.0.0.1", "127.1", "0x7f.0x1", "[::1]", "::1", "abc.123",
                      ".example.com", "example..com", "example.com..", "*.com", "a_b.net",
                      "a\n.net", "a b.net", "ab\x00.com", "-abc.com", "abc-.com", "xn--bad.com",
                      "a" * 64 + ".org", "a\u200bb.org"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                scan.normalize_domain(value)

    def test_parse_deduplicates_without_silently_discarding_errors(self):
        self.assertEqual(scan.parse_domains(" \t \n , "), [])
        self.assertEqual(scan.parse_domains("A.com, b.org\r\n\tA.COM. c.net，例子.com、xn--fsqu00a.COM"),
                         ["a.com", "b.org", "c.net", "xn--fsqu00a.com"])
        with self.assertRaisesRegex(ValueError, "第 2 筆") as error:
            scan.parse_domains("a.com, https://private:secret@b.com c.com")
        self.assertNotIn("secret", str(error.exception))


class DomainScanTests(unittest.TestCase):
    registry = "rdap.registry.example"
    services = {"services": [[["com"], ["http://invalid.example/", "https://" + registry + "/com/v1/"]]]}
    record = {"objectClassName": "domain", "ldhName": "EXAMPLE.COM"}

    def setUp(self):
        cache = patch.multiple(scan, _cache_until=0, _services={})
        cache.start()
        self.addCleanup(cache.stop)
        https = patch("http.client.HTTPSConnection")
        self.https = https.start()
        self.addCleanup(https.stop)
        self.conn = self.https.return_value
        self.conn.getresponse.side_effect = self.responses()
        self.bootstrap = self.response(200, self.services)
        self.lookup = self.response(200, self.record)

    def responses(self):
        yield self.bootstrap
        while True:
            yield self.lookup

    def response(self, status, data):
        response = MagicMock(status=status)
        response.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()
        return response

    def check(self, status, domain="example.com", expires_at=""):
        result = scan.check_domain(domain)
        self.assertEqual(set(result), {"status", "expires_at", "detail"})
        self.assertEqual(result["status"], status, result)
        self.assertEqual(result["expires_at"], expires_at)
        self.assertTrue(result["detail"])
        self.assertNotIn("secret", result["detail"])
        return result["detail"]

    def test_bootstrap_only_then_direct_registry_request_no_credentials(self):
        self.check("error", "https://secret.example.com")
        self.https.assert_not_called()
        self.check("unsupported", "example.unknown")
        self.check("registered", " EXAMPLE.COM. ")
        self.check("registered")
        self.assertEqual([c.args for c in self.https.call_args_list],
                         [("data.iana.org",), (self.registry,), (self.registry,)])
        self.assertEqual([c.args for c in self.conn.request.call_args_list],
                         [("GET", "/rdap/dns.json"), ("GET", "/com/v1/domain/example.com"),
                          ("GET", "/com/v1/domain/example.com")])
        for call in self.https.call_args_list:
            self.assertGreater(call.kwargs["timeout"], 0)
            self.assertLessEqual(call.kwargs["timeout"], 10)
        for call in self.conn.request.call_args_list:
            self.assertIsNone(call.kwargs["body"])
            self.assertNotIn("Authorization", call.kwargs["headers"])
        self.assertIn("application/rdap+json", self.conn.request.call_args.kwargs["headers"]["Accept"])
        self.assertEqual(self.conn.close.call_count, 3)

    def test_refresh_and_longest_matching_suffix(self):
        self.bootstrap = self.response(200, {"services": [
            [["tw"], ["https://other.example/"]], [["co.tw"], ["https://registry.example/rdap"]],
        ]})
        self.lookup = self.response(200, {"objectClassName": "domain", "unicodeName": "例子.co.tw"})
        self.check("registered", "例子.co.tw")
        self.assertEqual(self.https.call_args.args, ("registry.example",))
        self.assertEqual(self.conn.request.call_args.args, ("GET", "/rdap/domain/xn--fsqu00a.co.tw"))
        self.conn.getresponse.side_effect = [self.response(200, self.services), self.response(200, self.record)]
        with patch.object(scan.time, "monotonic", return_value=scan._cache_until + 1):
            self.check("registered")
        self.assertEqual(self.https.call_args.args, (self.registry,))

    def test_invalid_registry_bases_never_contacted(self):
        unsafe = ["http://host.example", "https://user:secret@host.example/", "https://host.example:444/",
                  "https://host.example/?next=something", "https://host.example/#anything",
                  "https://localhost/", "https://a.local/", "https://127.0.0.1/", "https://[::1]/",
                  "https://169.254.169.254/", "https://host.example/../", "https://host.example/\n"]
        self.bootstrap = self.response(200, {"services": [[["com"], unsafe]]})
        self.check("unsupported")
        self.https.assert_called_once()

    @patch.object(scan.sys, "platform", "darwin")
    @patch.object(scan.ssl, "HAS_TLSv1_3", False)
    @patch.object(scan.subprocess, "run")
    def test_twnic_on_legacy_macos_keeps_the_official_https_endpoint(self, run):
        base = "https://ccrdap.twnic.tw/tw/"
        self.bootstrap = self.response(200, {"services": [[["tw"], [base]]] + self.services["services"]})
        for name in ("sample.tw", "sample.com.tw"):
            data = dict(self.record, ldhName=name, events=[
                {"eventAction": "expiration", "eventDate": "2099-12-31T23:59:59Z"}])
            run.return_value.stdout = json.dumps(data).encode() + b"\n200"
            self.check("registered", name, expires_at="2099-12-31T23:59:59+00:00")
            command = run.call_args.args[0]
            self.assertEqual(command[:2], ["/usr/bin/curl", "--disable"])
            self.assertEqual(command[-2:], ["--url", base + "domain/" + name])
            for arg, value in (("--max-time", "8"), ("--max-redirs", "0"),
                               ("--proto", "=https"), ("--max-filesize", "1048576")):
                self.assertEqual(command[command.index(arg) + 1], value)
            self.assertFalse(set(command).intersection(("--location", "-L", "-k", "--insecure")))
            self.assertEqual(run.call_args.kwargs["env"], {})
            self.assertTrue(run.call_args.kwargs["check"])
        self.https.assert_called_once()
        self.check("registered", "example.com")
        with patch.object(scan.ssl, "HAS_TLSv1_3", True):
            self.lookup = self.response(200, dict(self.record, ldhName="sample.tw"))
            self.check("registered", "sample.tw")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.https.call_count, 3)

    @patch.object(scan.sys, "platform", "darwin")
    @patch.object(scan.ssl, "HAS_TLSv1_3", False)
    @patch.object(scan.subprocess, "run")
    def test_twnic_rate_limits_errors_and_mismatches_never_retry(self, run):
        self.bootstrap = self.response(200, {"services": [[["tw"], ["https://ccrdap.twnic.tw/tw/"]]]})
        for raw, expected in ((b"\n404", "not_found"), (b"secret\n429", "rate_limited"),
                              (b"secret\n302", "error"), (b"secret\n403", "error"),
                              (b"secret\n200", "error"), (b"[]\n200", "error"),
                              (b" " * 1048577 + b"{}\n200", "error"),
                              (json.dumps(self.record).encode() + b"\n200", "error")):
            run.return_value.stdout = raw
            self.check(expected, "sample.tw")
        for error in (FileNotFoundError("secret"), subprocess.TimeoutExpired("secret", 5),
                      subprocess.CalledProcessError(60, "secret")):
            run.side_effect = error
            self.check("error", "sample.tw")
        self.assertEqual(run.call_count, 11)
        self.https.assert_called_once()

    def test_http_statuses_never_redirect_retry_or_leak_body(self):
        for code, status in [(404, "not_found"), (429, "rate_limited"), (301, "error"), (302, "error"),
                             (307, "error"), (403, "error"), (503, "error")]:
            with self.subTest(code=code):
                self.lookup = self.response(code, {"errorCode": code, "description": ["secret"]})
                self.lookup.getheaders.return_value = [("Location", "https://other.example/secret")]
                detail = self.check(status)
                if status == "not_found":
                    self.assertIn("確認", detail)
        self.assertEqual(self.https.call_count, 8)

    def test_bootstrap_failure_is_never_domain_not_found(self):
        self.conn.getresponse.side_effect = [self.response(404, {}), self.response(429, {}),
                                             self.response(200, {"services": "secret"}), TimeoutError("secret")]
        for status in ("error", "rate_limited", "error", "error"):
            self.check(status)

    def test_bad_response_oversize_and_mismatched_domain(self):
        for data in (b"", b"not json", b" " * 1048577, [], {}, {"errorCode": 404},
                     dict(self.record, ldhName="other.com"), dict(self.record, objectClassName="entity"),
                     dict(self.record, status="pending delete"), dict(self.record, events={"secret": 1})):
            self.lookup = self.response(200, data)
            self.check("error")
            self.lookup.read.assert_called_once_with(1048577)

    def test_utc_expiration_and_other_event_dates(self):
        old = {"eventAction": "expiration", "eventDate": "2001-01-01T01:00:00+08:00"}
        future = {"eventAction": "expiration", "eventDate": "2099-01-01T00:00:00.000Z"}
        self.lookup = self.response(200, dict(self.record, events=[old], entities=[{"events": [future]}]))
        self.check("expired", expires_at="2000-12-31T17:00:00+00:00")
        self.lookup = self.response(200, dict(self.record, events=[future, old]))
        self.check("registered", expires_at="2099-01-01T00:00:00+00:00")
        for event in (dict(old, eventAction="registration"), dict(old, eventAction="registrar expiration"),
                      dict(old, eventDate="2001-01-01"), dict(old, eventDate="secret"),
                      dict(old, eventDate="2001-01-01T01:00:00+00:80"), dict(old, eventDate="2001-01-01X01:00:00Z")):
            self.lookup = self.response(200, dict(self.record, events=[event]))
            self.assertIn("未提供", self.check("registered"))

    def test_fractional_seconds_include_short_and_high_precision_times(self):
        for raw, expected in [("1", "100000"), ("12", "120000"), ("123456789", "123456")]:
            events = [{"eventAction": "expiration", "eventDate": f"2000-01-01T00:00:00.{raw}Z"}]
            self.lookup = self.response(200, dict(self.record, events=events))
            self.check("expired", expires_at=f"2000-01-01T00:00:00.{expected}+00:00")

    def test_redemption_and_restore_take_precedence_over_pending_delete(self):
        events = [{"eventAction": "expiration", "eventDate": "2000-01-01T00:00:00Z"}]
        for state, status in [(["pending delete"], "pending_delete"), (["pendingDelete"], "pending_delete"),
                              (["redemption period"], "redemption"), (["redemptionPeriod"], "redemption"),
                              (["pending delete", "redemption period"], "redemption"),
                              (["pending delete", "pending restore"], "redemption")]:
            with self.subTest(state=state):
                self.lookup = self.response(200, dict(self.record, status=state, events=events))
                self.check(status, expires_at="2000-01-01T00:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
