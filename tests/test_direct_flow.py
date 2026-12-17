"""使用暫存 HTTP 工作台，只有外部 OAuth、平台 API 為模擬回覆。"""
from http.client import HTTPConnection
import json
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import test_publishing as http
from serpwatch import direct, direct_http
from serpwatch.accounts import choice
from serpwatch.publishing import publication
from test_core import Base, KW


class DirectFlow(Base):
    server = http.PublishFlowTests.server
    visit = http.PublishFlowTests.visit
    form = http.PublishFlowTests.form

    def setUp(self):
        super().setUp()
        self.app = http.App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.url = self.server(http.signed_in_handler(self.app))
        self.callback = self.url + direct.CALLBACK
        self.csrf = self.app.publisher.csrf
        self.visit("/accounts?client=t")

    def post(self, action, **fields):
        form = dict(client="t", csrf=self.csrf, action=action, **fields)
        conn = HTTPConnection(urlsplit(self.url).netloc, timeout=5)
        try:
            conn.request("POST", "/accounts", urlencode(form), {"Content-Type": "application/x-www-form-urlencoded"})
            response = conn.getresponse()
            self.assertEqual(response.status, 303, response.read()[:120])
            return response.getheader("Location")
        finally:
            conn.close()

    def connect(self, platform="x", alias="編輯", *, subject="12345", token="test-only-token", **fields):
        page = self.post("create", platform=platform, mode="api", alias=alias, login_now="1", **fields)
        if page.startswith("/accounts?"):
            self.assertIn("resume=", page)
            settings = http.hidden(self.visit(page))
            self.assertIn("account_id", settings)
            for key in ("client", "csrf", "action"):
                settings.pop(key)
            page = self.post("configure_app", **settings, app_id="app123", app_secret="private-value",
                             redirect_uri=self.callback)
        params = parse_qs(urlsplit(page).query)
        self.assertTrue(page.startswith(direct.OAUTH[platform][0] + "?"))
        self.assertEqual(params["redirect_uri"], [self.callback])
        self.assertNotIn("private-value", page)
        if platform in ("x", "github", "youtube"):
            self.assertEqual(params["code_challenge_method"], ["S256"])
            self.assertEqual(len(params["code_challenge"][0]), 43)
        target = fields.get("external_id", "") or (subject if platform in ("youtube", "instagram", "facebook", "threads") else "")
        result = dict(identity="@editor", subject=subject, target=target)
        self.path = direct.CALLBACK + "?" + urlencode(dict(code="secret-code", state=params["state"][0]))
        with patch("serpwatch.direct.request", return_value=({"access_token": token}, {})) as exchange, \
                patch.object(direct.adapter(platform), "identify", return_value=result):
            self.visit(direct.CALLBACK + "?code=wrong&state=bad")
            exchange.assert_not_called()
            page = self.visit(self.path)
            self.assertIn("已驗證", page)
            self.assertNotIn(token, page)
            self.assertNotIn("private-value", self.visit("/accounts?client=t&apps=" + platform))
            count = exchange.call_count
            self.assertTrue(count)
            self.visit(self.path)
            self.assertEqual(exchange.call_count, count)
        acc = self.app.accounts.list("t")[0]
        self.assertNotIn("api_subject", acc)
        self.assertEqual(acc["state"], "connected")
        return acc

    def job(self, acc):
        self.tid = self.app.planner.add(self.client, "new", "發布", keyword=KW, platform=acc["platform"])
        self.editor = f"/plan/publish?client=t&task={self.tid}"
        return dict(self.form(), account_id=choice(acc))

    def receipt(self):
        for _ in range(300):
            with self.app.lock:
                if not self.app.publisher.inflight:
                    return publication(self.app.planner, self.tid)
            time.sleep(.01)
        self.fail("未完成")

    def test_first_setup_reuse_authorize_and_send_only_selected_account_once(self):
        self.connect(alias="別的帳號", subject="777", token="another-token")
        acc = self.connect()
        form = self.job(acc)
        self.assertIn("立即發布", self.visit(self.editor))
        user = {"data": {"username": "editor", "protected": False, "id": "12345"}}
        with patch("serpwatch.direct_text.request", side_effect=[(user, {}), ({"data": {"id": "9988"}}, {})]) as api, \
                patch("serpwatch.publishing.deliver") as hook, patch("serpwatch.media_browser.run") as browser:
            self.visit(http.EDIT, form)
            record = self.receipt()
            self.visit(http.EDIT, form, code=409)
            browser.assert_not_called()
            hook.assert_not_called()
        self.assertEqual([c.args[0] for c in api.call_args_list], ["GET", "POST"])
        self.assertTrue(all(c.kwargs["token"] == "test-only-token" for c in api.call_args_list))
        self.assertEqual(api.call_args.kwargs["json_body"]["text"], "公開標題\n\n第一行\n第二行")
        self.assertEqual(record["result_url"], "https://x.com/editor/status/9988")
        self.assertEqual((record["state"], record["synced"], record["account_id"]), ("published", 1, acc["id"]))
        self.assertEqual(self.app.planner.get(self.tid)["tracking"], 1)
        self.assertIn("發布後成效", self.visit(self.editor))
        self.assertNotIn("test-only-token", str(record))
        for path in self.app.direct.root.glob("*.json"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_revoked_or_mismatched_grant_blocks_publish(self):
        acc = self.connect("linkedin", external_id="42")
        form = self.job(acc)
        path = next(self.app.direct.root.glob("grant-*.json"))
        saved = json.loads(path.read_text())
        for key, value in (("target", "44"), ("client_id", "other"), ("account_id", 0), ("subject", "123")):
            path.write_text(json.dumps(dict(saved, **{key: value})))
            with patch("serpwatch.direct_text.publish") as api:
                self.visit(http.EDIT, form, code=400)
                api.assert_not_called()
                self.assertEqual(self.app.accounts.list("t")[0]["state"], "unbound")
        path.write_text(json.dumps(saved))
        self.post("disable", account_id=acc["id"], version=acc["version"])
        self.assertFalse(path.exists())
        self.visit(http.EDIT, form, code=409)

    def test_reauthorization_cannot_switch_subject(self):
        acc = self.connect()
        path = self.post("login", account_id=acc["id"], version=acc["version"])
        state = parse_qs(urlsplit(path).query)["state"][0]
        with patch("serpwatch.direct.request", return_value=({"access_token": "different"}, {})), \
                patch("serpwatch.direct_text.identify", return_value=dict(subject="999", target="", identity="@other")):
            self.visit(direct.CALLBACK + "?code=ok&state=" + state)
        current = self.app.accounts.list("t")[0]
        self.assertEqual(current["state"], "failed")
        self.assertEqual(current["identity"], "@editor")
        self.assertNotIn("different", next(self.app.direct.root.glob("grant-*.json")).read_text())

    def test_invalid_receipt_is_pending_without_resend(self):
        acc = self.connect()
        form = self.job(acc)
        with patch("serpwatch.direct_text.publish", return_value=("published", "https://invalid.example/post", "ok")) as api:
            self.visit(http.EDIT, form)
            self.assertEqual(self.receipt()["state"], "pending")
            self.visit(http.EDIT, form, code=409)
            api.assert_called_once()
            self.assertFalse(self.app.planner.get(self.tid)["tracking"])

    def test_cancel_and_stale_oauth_callback_cannot_override_account(self):
        acc = self.connect()
        page = self.post("login", account_id=acc["id"], version=acc["version"])
        state = parse_qs(urlsplit(page).query)["state"][0]
        waiting = self.app.accounts.list("t")[0]
        self.assertIn("取消登入", self.visit("/accounts?client=t"))
        self.post("cancel_oauth", account_id=acc["id"], version=waiting["version"])
        with patch("serpwatch.direct.request") as exchange:
            self.visit(direct.CALLBACK + "?code=ignored&state=" + state)
            exchange.assert_not_called()
        self.assertEqual(self.app.accounts.list("t")[0]["state"], "unbound")

    def test_missing_write_scope_never_binds_an_account(self):
        acc = self.connect()
        page = self.post("login", account_id=acc["id"], version=acc["version"])
        state = parse_qs(urlsplit(page).query)["state"][0]
        with patch("serpwatch.direct.request", return_value=({"access_token": "sample", "scope": "tweet.read"}, {})), \
                patch("serpwatch.direct_text.identify") as identify:
            self.visit(direct.CALLBACK + "?code=abc&state=" + state)
            identify.assert_not_called()
        self.assertEqual(self.app.accounts.list("t")[0]["state"], "failed")

    def test_config_rotation_invalidates_all_accounts_of_the_platform(self):
        acc = self.connect()
        other = self.connect("github")
        self.assertIn("x", self.app.planner._connected_platforms("t"))
        self.post("configure_app", platform="x", app_id="app123", app_secret="changed",
                  app_rev=self.app.direct.config("x")["rev"], redirect_uri=self.callback)
        self.assertNotIn("x", self.app.planner._connected_platforms("t"))
        states = {a["id"]: a["state"] for a in self.app.accounts.list("t")}
        self.assertEqual(states, {acc["id"]: "unbound", other["id"]: "connected"})

    def test_legacy_browser_grant_must_be_explicitly_upgraded(self):
        self.post("create", platform="facebook", mode="browser", alias="舊帳號")
        acc = self.app.accounts.list("t")[0]
        page = self.post("authorize", account_id=acc["id"], version=acc["version"])
        self.assertIn("apps=facebook", page)
        updated = self.app.accounts.list("t")[0]
        self.assertEqual((acc["id"], "api", "unbound"), (updated["id"], updated["mode"], updated["state"]))

    def test_all_provider_routes_have_setup_and_persist_verified_grants(self):
        for platform in direct.OAUTH:
            with self.subTest(platform=platform):
                acc = self.connect(platform)
                grant = self.app.direct.grant(self.app.accounts._get("t", acc["id"]))[1]
                self.assertEqual(grant["platform"], platform)
                self.job(acc)
                self.assertIn('data-api="' + platform + '"', self.visit(self.editor))

    def test_refreshes_token_before_publish_only(self):
        acc = self.connect()
        form = self.job(acc)
        path = next(self.app.direct.root.glob("grant-*.json"))
        expired = dict(json.loads(path.read_text()), expires=1, refresh="before")
        path.write_text(json.dumps(expired))
        with patch("serpwatch.direct.request", return_value=({"access_token": "new", "refresh_token": "after"}, {})) as request, \
                patch("serpwatch.direct_text.publish", return_value=("failed", "", "拒絕")) as send:
            self.visit(http.EDIT, form)
            self.assertEqual(self.receipt()["state"], "failed")
            request.assert_called_once()
            self.assertEqual(request.call_args.kwargs["form"]["refresh_token"], "before")
            self.assertEqual(send.call_args.args[1]["token"], "new")
            self.assertEqual(json.loads(path.read_text())["refresh"], "after")

    def test_instagram_image_required_and_saved(self):
        acc = self.connect("instagram")
        form = self.job(acc)
        self.assertIn('name="media_url"', self.visit(self.editor))
        self.visit(http.EDIT, form, code=400)
        image = "https://media.example/brand.jpg"
        self.visit(http.EDIT, dict(form, action="draft", media_url=image))
        self.assertEqual(self.receipt()["media_url"], image)
        self.assertIn(image, self.visit(self.editor))

    def test_instagram_tag_exact_caption_and_character_limit(self):
        acc = self.connect("instagram")
        form = dict(self.job(acc), public_tag=KW, media_url="https://media.example/brand.jpg")
        with patch.object(self.app.direct, "publish", return_value=(
                "published", "https://www.instagram.com/p/XYZ/", "")) as dispatch:
            self.visit(http.EDIT, dict(form, content="文"*2192), 400)
            dispatch.assert_not_called()
            self.visit(http.EDIT, dict(form, content="照片\n#" + KW))
            self.assertEqual(self.receipt()["state"], "published")
            self.assertEqual(dispatch.call_args.args[1]["content"], "照片\n#" + KW)

    def test_video_upload_includes_selected_file_and_cleans_up(self):
        acc = self.connect("youtube")
        form = dict(self.job(acc), video_confirm="1", video_privacy="private", made_for_kids="0")
        self.visit(http.EDIT, dict(form, _video="/tmp/video.mp4"), code=400)
        parts = ['--abc\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (k, v) for k, v in form.items()]
        parts.append('--abc\r\nContent-Disposition: form-data; name="video"; filename="video.mp4"\r\n'
                     'Content-Type: video/mp4\r\n\r\nmovie\r\n--abc--\r\n')
        upload = "".join(parts).encode()
        headers = {"Origin": self.url, "Content-Type": "multipart/form-data; boundary=abc"}
        self.visit(http.EDIT, upload.replace(self.csrf.encode(), b"stale"), code=409, headers=headers)
        self.assertFalse(list(self.app.direct.root.glob("upload-*")))
        seen = []

        def send(platform, grant, payload):
            seen.append((payload["video_path"].read_bytes(), payload["video_privacy"], payload["made_for_kids"]))
            return "uploaded", "https://www.youtube.com/watch?v=12345678901", "私人影片"

        with patch("serpwatch.direct_youtube.publish", side_effect=send):
            self.visit(http.EDIT, upload, headers=headers)
            self.assertEqual(self.receipt()["state"], "uploaded")
        self.assertEqual(seen, [(b"movie", "private", False)])
        self.assertFalse(list(self.app.direct.root.glob("upload-*")))
        self.assertFalse(self.app.planner.get(self.tid)["tracking"])
        self.assertNotIn("核對發布結果", self.visit(self.editor))
        self.assertIn("查看上傳結果", self.visit("/plan?client=t"))
        self.assertFalse(self.app.accounts.list("t")[0]["pending_task"])


class SecureClient(unittest.TestCase):
    def test_no_redirects_with_tokens(self):
        with patch("serpwatch.direct_http.http.client.HTTPSConnection") as conn:
            reply = conn.return_value.getresponse.return_value
            reply.status = 302
            reply.read.return_value = b"redirect"
            with self.assertRaises(direct_http.APIError) as exc:
                direct_http.request("GET", "https://api.x.com/2/users/me", token="private")
            self.assertEqual(exc.exception.status, 302)
            self.assertNotIn("private", str(exc.exception))
            conn.assert_called_once()
            conn.return_value.close.assert_called_once()

    def test_auth_error_and_empty_response(self):
        with patch("serpwatch.direct_http.http.client.HTTPSConnection") as conn:
            reply = conn.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = b""
            reply.getheaders.return_value = [("Location", "https://example.test")]
            data, headers = direct_http.request("POST", "https://api.x.com/", form={"code": "code"})
            self.assertEqual((data, headers), ({}, {"location": "https://example.test"}))
            reply.status = 401
            reply.read.return_value = b'{"error":"private"}'
            with self.assertRaises(direct_http.APIError) as exc:
                direct_http.request("POST", "https://api.x.com/", token="secret")
            self.assertEqual(exc.exception.data["error"], "private")
            self.assertNotIn("private", str(exc.exception))
