"""以模擬的官方 API 回覆檢查直接發文，不連網、不使用真實授權。"""
import unittest
from unittest.mock import patch

from serpwatch.direct_http import APIError
from serpwatch.direct_text import identify, publish


TOKEN = "mock-token-not-a-secret"
PAYLOAD = dict(operation="create", title="標題", content="兩段\n文字", media_url="")
X_USER = {"id": "123", "username": "writer", "protected": False}
LI_USER = {"sub": "1_A-b", "name": "撰稿人"}
GH_USER = {"id": 345, "login": "writer"}
GH_ID = "b" * 32
GIST = dict(id=GH_ID, html_url="https://gist.github.com/writer/" + GH_ID, public=True, owner=GH_USER)
ORG = {"impersonator": "urn:li:person:1_A-b", "organization": "urn:li:organization:987",
       "status": {"com.linkedin.organization.Approved": {}},
       "action": {"organizationContentAuthorizationAction": {"actionType": "ORGANIC_SHARE_CREATE"}}}


class DirectTextTests(unittest.TestCase):
    def setUp(self):
        mock = patch("serpwatch.direct_text.request")
        self.http = mock.start()
        self.addCleanup(mock.stop)

    def grant(self, platform, target=""):
        return dict(identify(platform, TOKEN, target), token=TOKEN)

    def test_x_checks_public_account_and_uses_confirmed_handle_and_post_id(self):
        self.http.return_value = {"data": X_USER}, {}
        grant = self.grant("x")
        self.assertEqual((grant["identity"], grant["subject"], grant["target"]), ("@writer", "123", ""))
        self.http.assert_called_once_with("GET", "https://api.x.com/2/users/me",
                                          token=TOKEN, params={"user.fields": "protected"})
        self.http.side_effect = [({"data": X_USER}, {}), ({"data": {"id": "654"}}, {})]
        state, url, _ = publish("x", grant, PAYLOAD)
        self.assertEqual((state, url), ("published", "https://x.com/writer/status/654"))
        post = self.http.call_args
        self.assertEqual(post.args, ("POST", "https://api.x.com/2/tweets"))
        self.assertEqual(post.kwargs["json_body"], {"text": "標題\n\n兩段\n文字"})
        self.assertEqual(post.kwargs["token"], TOKEN)

    def test_linkedin_member_escapes_plain_text_and_uses_receipt_header(self):
        self.http.side_effect = [(LI_USER, {}), (LI_USER, {}), ({}, {"x-restli-id": "urn%3Ali%3AugcPost%3A777"})]
        result = publish("linkedin", self.grant("linkedin"), dict(PAYLOAD, content="(A) @name #tag * \\"))
        self.assertEqual(result[:2], ("published", "https://www.linkedin.com/feed/update/urn:li:ugcPost:777/"))
        post = self.http.call_args
        self.assertEqual(post.args, ("POST", "https://api.linkedin.com/rest/posts"))
        self.assertEqual(post.kwargs["headers"]["X-Restli-Protocol-Version"], "2.0.0")
        body = post.kwargs["json_body"]
        self.assertEqual(body["author"], "urn:li:person:1_A-b")
        self.assertEqual(body["commentary"], "標題\n\n" + r"\(A\) \@name \#tag \* \\")
        self.assertEqual((body["visibility"], body["lifecycleState"]), ("PUBLIC", "PUBLISHED"))

    def test_company_authorization_is_checked_on_connection_and_again_before_sending(self):
        self.http.side_effect = [(LI_USER, {}), (ORG, {})] * 2 + [({}, {"x-restli-id": "urn:li:share:234"})]
        grant = self.grant("linkedin", "987")
        self.assertEqual(grant["target"], "987")
        result = publish("linkedin", grant, PAYLOAD)
        self.assertEqual(result[:2], ("published", "https://www.linkedin.com/feed/update/urn:li:share:234/"))
        for check in self.http.call_args_list[1:4:2]:
            self.assertEqual(check.args[0], "GET")
            self.assertIn("urn%3Ali%3Aorganization%3A987", check.args[1])
            self.assertIn("ORGANIC_SHARE_CREATE", check.args[1])
        self.assertEqual(self.http.call_args.kwargs["json_body"]["author"], ORG["organization"])

    def test_org_authorization_must_match_member_organization_and_action(self):
        grant = dict(token=TOKEN, target="987", subject=LI_USER["sub"], identity=LI_USER["name"])
        for change in ({"status": {"com.linkedin.organization.Denied": {}}}, {"impersonator": "urn:li:person:other"},
                       {"organization": "urn:li:organization:2"}, {"action": {"type": {"actionType": "READ"}}}):
            with self.subTest(change=change):
                self.http.side_effect = [(LI_USER, {}), (dict(ORG, **change), {})]
                self.assertEqual(publish("linkedin", grant, PAYLOAD)[0], "failed")
        self.assertTrue(all(call.args[0] == "GET" for call in self.http.call_args_list))

    def test_gist_requires_write_scope_and_confirms_public_receipt_owner_and_url(self):
        auth = GH_USER, {"x-oauth-scopes": "read:user, gist"}
        self.http.side_effect = [auth, auth, (GIST, {})]
        grant = self.grant("github")
        self.assertEqual(publish("github", grant, PAYLOAD)[:2], ("published", GIST["html_url"]))
        post = self.http.call_args
        self.assertEqual(post.args, ("POST", "https://api.github.com/gists"))
        self.assertEqual(post.kwargs["json_body"], {
            "description": "標題", "public": True, "files": {"README.md": {"content": PAYLOAD["content"]}}})
        for change in ({"public": False}, {"owner": dict(GH_USER, id=1)}, {"html_url": "https://example.org/b"}):
            with self.subTest(change=change):
                self.http.side_effect = [auth, (dict(GIST, **change), {})]
                self.assertEqual(publish("github", grant, PAYLOAD)[:2], ("pending", ""))

    def test_invalid_or_private_account_and_expired_grants_do_not_disclose_secrets(self):
        for platform, result in (("github", (GH_USER, {"x-oauth-scopes": "read:user, notgist"})),
                                 ("x", ({"data": dict(X_USER, protected=True)}, {})),
                                 ("x", ({"data": dict(X_USER, username="../x")}, {})),
                                 ("linkedin", (dict(LI_USER, name=TOKEN), {})),
                                 ("linkedin", APIError(403, {"error": TOKEN}))):
            with self.subTest(platform=platform):
                self.http.side_effect = [result]
                with self.assertRaises(ValueError) as exc:
                    self.grant(platform)
                self.assertNotIn(TOKEN, str(exc.exception))

    def test_target_and_payload_validation_precede_any_request(self):
        for platform, target in (("linkedin", "123/other"), ("github", "1"), ("x", "2"), ("other", "")):
            with self.assertRaises(ValueError):
                self.grant(platform, target)
        for change in ({"operation": "update"}, {"target_url": "https://example.org"},
                       {"media_url": "https://example.org/image.jpg"}, {"content": " "}):
            self.assertEqual(publish("x", {}, dict(PAYLOAD, **change))[0], "failed")
        self.http.assert_not_called()

    def test_identity_mismatch_or_failed_preflight_cannot_post(self):
        grant = dict(token=TOKEN, subject="456", target="", identity="@writer")
        self.http.side_effect = [({"data": X_USER}, {}), APIError(0, {"message": TOKEN})]
        for _ in range(2):
            state, url, message = publish("x", grant, PAYLOAD)
            self.assertEqual((state, url), ("failed", ""))
            self.assertNotIn(TOKEN, message)
        self.assertTrue(all(call.args[0] == "GET" for call in self.http.call_args_list))

    def test_uncertain_post_stays_pending_explicit_rejection_fails_neither_is_retried(self):
        grant = dict(token=TOKEN, subject="123", target="", identity="@writer")
        for response, expected in ((APIError(0), "pending"), (APIError(503), "pending"), (APIError(408), "pending"),
                                   (({"data": {"id": "123/evil"}}, {}), "pending"), (({}, {}), "pending"),
                                   (APIError(403, {"message": TOKEN}), "failed"), (APIError(429), "failed")):
            with self.subTest(response=response):
                self.http.reset_mock()
                self.http.side_effect = [({"data": X_USER}, {}), response]
                state, url, message = publish("x", grant, PAYLOAD)
                self.assertEqual((state, url), (expected, ""))
                self.assertNotIn(TOKEN, message)
                self.assertEqual([call.args[0] for call in self.http.call_args_list], ["GET", "POST"])
