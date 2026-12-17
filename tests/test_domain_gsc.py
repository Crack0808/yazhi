"""模擬簽名及所有 Google API 呼叫，不使用真實服務帳戶。"""
import base64
import json
import os
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import quote

from serpwatch import domain_gsc as gsc
from serpwatch.direct_http import APIError


SITE = "https://www.example.com/blog"
DOMAIN = "sc-domain:example.com"
EMAIL = "fixture@project.iam.gserviceaccount.com"
KEY = "-----BEGIN PRIVATE KEY-----\nc2VjcmV0\n-----END PRIVATE KEY-----\n"
TOKEN = "ya29.fake_secret"
AUTH = {"access_token": TOKEN, "token_type": "Bearer"}
GRANT = {"prop": SITE + "/", "client_email": EMAIL, "private_key": KEY}
RAW = json.dumps({"type": "service_account", "client_email": EMAIL, "private_key": KEY,
                  "token_uri": "https://other.example/token", "private_key_id": "secret",
                  "credential_source": {"file": "/secret"}})
ARTICLE = SITE + "/?p=44"


def decode(text):
    return json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))


class SearchConsoleTests(unittest.TestCase):
    def setUp(self):
        http = patch.object(gsc, "request")
        self.http = http.start()
        self.addCleanup(http.stop)
        signer = patch.object(gsc.subprocess, "run")
        self.signer = signer.start()
        self.addCleanup(signer.stop)
        self.signer.return_value = subprocess.CompletedProcess([], 0, b"signature")

    def reply(self, data):
        self.http.side_effect = [(AUTH, {}), (data, {})]

    def fails(self, func, *args):
        with self.assertRaises(ValueError) as raised:
            func(*args)
        for secret in ("secret", EMAIL, KEY, "c2VjcmV0"):
            self.assertNotIn(secret, str(raised.exception))

    def test_authorize_uses_only_expected_fields_and_readonly_scope(self):
        self.reply({"siteUrl": SITE + "/", "permissionLevel": "siteFullUser"})
        with patch.object(gsc.time, "time", return_value=1234567890):
            grant = gsc.verify(SITE, "", RAW)
        self.assertEqual(grant, GRANT)
        token, get = self.http.call_args_list
        self.assertEqual(token.args, ("POST", "https://oauth2.googleapis.com/token"))
        self.assertEqual(get.args, ("GET", "https://www.googleapis.com/webmasters/v3/sites/"
                                          "https%3A%2F%2Fwww.example.com%2Fblog%2F"))
        self.assertEqual(get.kwargs["token"], TOKEN)
        form = token.kwargs["form"]
        self.assertEqual(form["grant_type"], "urn:ietf:params:oauth:grant-type:jwt-bearer")
        header, claims, signature = form["assertion"].split(".")
        self.assertEqual(decode(header), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(decode(claims), {
            "aud": "https://oauth2.googleapis.com/token", "iss": EMAIL, "iat": 1234567890, "exp": 1234568190,
            "scope": "https://www.googleapis.com/auth/webmasters.readonly"})
        self.assertEqual(self.signer.call_args.kwargs["input"], (header + "." + claims).encode())
        self.assertEqual(signature, "c2lnbmF0dXJl")
        self.assertNotIn("c2VjcmV0", repr(self.http.call_args_list))

    def test_anonymous_private_file_is_closed_on_success_and_failure(self):
        observed = []

        def sign(command, **kwargs):
            fd, = kwargs["pass_fds"]
            self.assertEqual(command, ["/usr/bin/openssl", "dgst", "-sha256", "-binary", "-passin", "pass:",
                                       "-sign", f"/dev/fd/{fd}"])
            self.assertEqual(kwargs["env"], {"OPENSSL_CONF": os.devnull})
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertLessEqual(kwargs["timeout"], 10)
            self.assertTrue(kwargs["check"])
            self.assertNotIn("c2VjcmV0", repr(kwargs))
            self.assertEqual(os.fstat(fd).st_mode & 0o777, 0o600)
            self.assertEqual(os.fstat(fd).st_nlink, 0)
            self.assertEqual(os.read(fd, 8192), KEY.encode())
            observed.append(fd)
            if len(observed) > 1:
                raise subprocess.TimeoutExpired("secret", 5)
            return subprocess.CompletedProcess([], 0, b"signature")

        self.signer.side_effect = sign
        self.reply({"siteUrl": DOMAIN, "permissionLevel": "siteOwner"})
        self.assertEqual(gsc.verify(SITE, DOMAIN, RAW)["prop"], DOMAIN)
        with self.assertRaises(OSError):
            os.fstat(observed[-1])
        self.fails(gsc.verify, SITE, DOMAIN, RAW)
        with self.assertRaises(OSError):
            os.fstat(observed[-1])
        self.assertEqual(self.http.call_count, 2)

    def test_domain_and_ancestor_url_properties(self):
        for prop, expected in ((DOMAIN, DOMAIN), ("https://WWW.EXAMPLE.COM", "https://www.example.com/"),
                               ("https://www.example.com/blog/", SITE + "/")):
            self.reply({"siteUrl": expected, "permissionLevel": "siteOwner"})
            self.assertEqual(gsc.verify(SITE, prop, RAW)["prop"], expected)
        for prop in (DOMAIN, "https://example.com/"):
            self.reply({"siteUrl": prop, "permissionLevel": "siteOwner"})
            self.assertEqual(gsc.verify("https://example.com", prop, RAW)["prop"], prop)

    def test_refuses_unrelated_and_invalid_properties_before_signing(self):
        for prop in ("sc-domain:ample.com", "sc-domain:example.com.bad", "sc-domain:example.com/",
                     "https://example.com/", SITE + "/sub/", SITE[:-1], SITE + "/../", SITE + "?x=y",
                     "https://secret@www.example.com/", "http://www.example.com/", []):
            with self.subTest(prop=prop):
                self.fails(gsc.verify, SITE, prop, RAW)
        self.signer.assert_not_called()
        self.http.assert_not_called()

    def test_invalid_json_and_keys_never_send_data(self):
        for raw in ("", "secret", "{}", "[]", None, "a" * 65537, json.dumps(dict(GRANT, type="external_account")),
                    json.dumps(dict(GRANT, client_email="secret@invalid.example")),
                    json.dumps(dict(GRANT, private_key="/secret")), json.dumps(dict(GRANT, private_key=KEY * 2)),
                    json.dumps(dict(GRANT, private_key=KEY.replace("PRIVATE", "ENCRYPTED PRIVATE")))):
            self.fails(gsc.verify, SITE, DOMAIN, raw)
        self.http.assert_not_called()
        self.signer.assert_not_called()

    def test_requires_exact_property_and_full_or_owner_permissions(self):
        for prop, role in [(DOMAIN, "siteUnverifiedUser"), (DOMAIN, "siteRestrictedUser"), (DOMAIN, None),
                           ("sc-domain:other.example", "siteOwner")]:
            self.reply({"siteUrl": prop, "permissionLevel": role})
            self.fails(gsc.verify, SITE, DOMAIN, RAW)

    def test_inspection_is_scoped_to_the_index_verdict(self):
        for verdict, expected in [("PASS", "indexed"), ("FAIL", "excluded"), ("NEUTRAL", "excluded"),
                                  ("VERDICT_UNSPECIFIED", "unknown"), ("PARTIAL", "unknown"), (None, "unknown")]:
            result = {"verdict": verdict, "coverageState": "secret", "indexingState": "INDEXING_ALLOWED"}
            self.reply({"inspectionResult": {"indexStatusResult": result, "richResultsResult": {"verdict": "PASS"}}})
            answer = gsc.inspect(GRANT, ARTICLE)
            self.assertEqual(answer["status"], expected)
            self.assertNotIn("secret", answer["detail"])
            call = self.http.call_args
            self.assertEqual(call.args, ("POST", "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"))
            self.assertEqual(call.kwargs["json_body"], {"siteUrl": SITE + "/", "inspectionUrl": ARTICLE,
                                                         "languageCode": "zh-TW"})
            self.assertEqual(call.kwargs["token"], TOKEN)
        self.reply({"inspectionResult": {}})
        self.assertEqual(gsc.inspect(GRANT, ARTICLE)["status"], "unknown")

    def test_sitemap_uses_write_scope_and_no_body(self):
        sitemap = SITE + "/sitemap.xml?kind=all&part=1"
        self.reply({})
        self.assertIsNone(gsc.submit(dict(GRANT, prop=DOMAIN), sitemap))
        token, put = self.http.call_args_list
        claims = decode(token.kwargs["form"]["assertion"].split(".")[1])
        self.assertEqual(claims["scope"], "https://www.googleapis.com/auth/webmasters")
        self.assertEqual(put.args, ("PUT", "https://www.googleapis.com/webmasters/v3/sites/"
                                          "sc-domain%3Aexample.com/sitemaps/" + quote(sitemap, safe="")))
        self.assertEqual(put.kwargs["token"], TOKEN)
        self.assertEqual(set(put.kwargs), {"token", "timeout"})
        self.reply({"unexpected": "secret"})
        self.fails(gsc.submit, GRANT, sitemap)

    def test_out_of_scope_url_never_sent(self):
        for url in (None, "https://example.com/sitemap.xml", "https://www.example.com:8443/blog/post",
                    "http://www.example.com/blog/post", "https://www.example.com/blogging/post",
                    "https://www.example.com/blog/../a.xml", SITE + "/%2e%2e/a.xml", SITE + "/a%2fb",
                    SITE + "/a\\b", SITE + "/post#secret", "https://secret@www.example.com/blog/"):
            with self.subTest(url=url):
                self.fails(gsc.inspect, GRANT, url)
                self.fails(gsc.submit, GRANT, url)
        self.fails(gsc.submit, dict(GRANT, prop=DOMAIN), "https://otherexample.com/sitemap.xml")
        self.fails(gsc.inspect, dict(GRANT, prop=DOMAIN), "https://example.com.other/blog")
        self.http.assert_not_called()
        self.signer.assert_not_called()

    def test_signing_network_and_reply_errors_are_redacted_without_retry(self):
        self.signer.side_effect = OSError("secret")
        self.fails(gsc.inspect, GRANT, ARTICLE)
        self.http.assert_not_called()
        self.signer.side_effect = None
        for error in (APIError(401, {"message": "secret"}), TimeoutError("secret"),
                      ({"access_token": "secret\n"}, {}), ({"error": TOKEN}, {})):
            self.http.side_effect = [error]
            self.fails(gsc.inspect, GRANT, ARTICLE)
        for error in (APIError(403, {"message": "secret"}), APIError(429), APIError(500), OSError("secret"),
                      ({"error": TOKEN}, {}), ({}, {}), ({"inspectionResult": {"indexStatusResult": "secret"}}, {})):
            self.http.side_effect = [(AUTH, {}), error]
            self.fails(gsc.inspect, GRANT, ARTICLE)


if __name__ == "__main__":
    unittest.main()
