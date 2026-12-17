"""用隔離的 HTTP 工作台核對登入、素材與單次發布，不與真實平台通訊。"""
from unittest.mock import patch

import test_media_publish as media
import test_publishing as http
from test_video_form import multipart, TYPE, CLIP
from test_core import Base, KW
from serpwatch.accounts import choice
from serpwatch.media_browser import NotStarted
from serpwatch.media_platforms import BROWSER_PERMISSION, REQUIRES_PERMISSION, browser_receipt


IDENTITY = {
    "facebook": "https://www.facebook.com/editor",
    "threads": "https://www.threads.com/@editor",
    "instagram": "https://www.instagram.com/editor",
    "youtube": "https://www.youtube.com/@editor",
}
RECEIPTS = {
    "facebook": IDENTITY["facebook"] + "/posts/123",
    "threads": IDENTITY["threads"] + "/post/abc",
    "instagram": "https://www.instagram.com/p/abc/",
    "youtube": "https://www.youtube.com/post/abc",
}
IMAGE = ("image", b"\xff\xd8\xffexample\xff\xd9", "test.JPG", "image/jpeg")


class LocalSocial(Base):
    server = media.MediaFlow.server
    visit = media.MediaFlow.visit
    form = media.MediaFlow.form
    create = media.MediaFlow.create
    receipt = media.MediaFlow.receipt

    def setUp(self):
        super().setUp()
        self.app = http.App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.url = self.server(http.signed_in_handler(self.app))
        runner = patch("serpwatch.media_browser.run")
        self.browser = runner.start()
        self.addCleanup(runner.stop)
        for path in ("serpwatch.publishing.deliver", "serpwatch.direct.Direct.publish",
                     "serpwatch.account_auth.connect", "serpwatch.direct.Direct.begin"):
            prevent = patch(path, side_effect=AssertionError("unexpected outbound transport"))
            stub = prevent.start()
            self.addCleanup(prevent.stop)
            self.addCleanup(stub.assert_not_called)

    def connect(self, platform):
        self.browser.return_value = dict(state="connected", identity=IDENTITY[platform])
        fields = {"browser_permit":"1"} if platform == "youtube" else {}
        account = self.create(platform=platform, salon="", **fields)
        self.assertEqual(account["state"], "connected")
        if platform == "youtube":
            self.assertTrue(account["permitted"])
        else:
            self.assertNotIn("permitted", account)
        self.assertNotIn("channel_rev", account)
        self.assertIn(platform, self.app.planner._connected_platforms("t"))
        self.assertEqual(self.browser.call_args.args[1]["channel_rev"], BROWSER_PERMISSION if fields else "")
        self.tid = self.app.planner.add(self.client, "new", "測試", keyword=KW, platform=platform)
        self.editor = f"/plan/publish?client=t&task={self.tid}"
        return dict(self.form(), account_id=choice(account))

    def send_photo(self, form, code=200, photo=IMAGE):
        upload = multipart(*[(key, str(value).encode()) for key, value in form.items()], photo)
        self.visit(http.EDIT, upload, code=code, headers={"Origin":self.url, "Content-Type":TYPE})

    def test_written_consent_is_specific_to_youtube(self):
        self.assertEqual(REQUIRES_PERMISSION, {"youtube"})
        for key in REQUIRES_PERMISSION:
            self.visit("/accounts", dict(action="create", platform=key, client="t", alias="test",
                       csrf=self.app.publisher.csrf, mode="browser", login_now="1"), 400)
        self.assertEqual(self.app.accounts.list("t"), [])
        self.browser.assert_not_called()

    def test_retired_provider_cannot_receive_login_or_content(self):
        csrf = self.app.publisher.csrf
        for action in ("create", "social_connect", "authorize_social"):
            self.visit("/accounts", dict(action=action, platform="threads", client="t", alias="test",
                       csrf=csrf, mode="zernio", login_now="1"), 400)
        self.assertNotIn("zernio", self.visit("/accounts?client=t&social=1").lower())
        self.assertEqual(self.app.accounts.list("t"), [])
        self.browser.assert_not_called()

    def test_legacy_rows_keep_history_and_need_fresh_login(self):
        db = self.app.store.conn
        with db:
            db.execute("INSERT INTO media_accounts(client_id,platform,mode,profile,alias,state,identity)"
                       " VALUES('t','facebook','zernio',?,'editor','connected','old')", ("f" * 32,))
        row = self.app.accounts.list("t")[0]
        self.assertEqual(row["state"], "unbound")
        self.assertNotIn("facebook", self.app.planner._connected_platforms("t"))
        form = dict(client="t", csrf=self.app.publisher.csrf, action="local_login", account_id=row["id"],
                    version=row["version"])
        directory = self.visit("/accounts?client=t")
        self.assertIn('value="local_login"', directory)
        self.assertNotIn('name="browser_permit"', directory)
        self.browser.return_value = dict(state="connected", identity=IDENTITY["facebook"])
        mock = patch("serpwatch.accounts.Thread")
        with mock as thread:
            thread.return_value.start.side_effect = lambda: thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
            self.visit("/accounts", form)
        current = self.app.accounts.list("t")[0]
        self.assertEqual((current["id"], current["state"], current["mode"]), (row["id"], "connected", "browser"))

    def test_meta_verified_login_needs_no_local_attestation_even_after_edit(self):
        for platform in ("facebook", "instagram", "threads"):
            with self.subTest(platform=platform):
                self.connect(platform)
                account = self.app.accounts.list("t")[0]
                edit = self.visit("/accounts?client=t&edit=" + str(account["id"]))
                self.assertNotIn('name="browser_permit"', edit)
                self.visit("/accounts", dict(http.hidden(edit), alias="renamed"))
                changed = self.app.accounts.list("t")[0]
                self.assertEqual((changed["identity"], changed["state"]), (IDENTITY[platform], "connected"))
                self.assertIn("撰寫文章", self.visit("/accounts?client=t"))

    def test_youtube_permission_removal_disables_saved_login_and_stale_form(self):
        form = self.connect("youtube")
        account = self.app.accounts.list("t")[0]
        self.visit("/accounts", dict(client="t", csrf=self.app.publisher.csrf, action="edit",
                   account_id=account["id"], version=account["version"], alias=account["alias"]))
        self.assertNotIn("youtube", self.app.planner._connected_platforms("t"))
        self.assertFalse(self.app.accounts.list("t")[0]["permitted"])
        self.visit(http.EDIT, form, 409)
        self.browser.assert_called_once()

    def test_all_text_posts_local_once_without_working_webhook(self):
        (self.tmp / "publish-settings.json").write_text("{")
        for key in ("facebook", "threads", "youtube"):
            with self.subTest(key=key):
                form = self.connect(key)
                page = self.visit(self.editor)
                self.assertIn("Chrome · ", page)
                self.assertNotIn('name="video"', page)
                self.assertNotIn('name="image"', page)
                self.browser.reset_mock()
                self.browser.return_value = dict(state="published", url=RECEIPTS[key])
                if key == "threads":
                    self.visit(http.EDIT, dict(form, content="字" * 500), 400)
                self.visit(http.EDIT, form)
                result = self.receipt()
                self.assertEqual((result["state"], result["synced"]), ("published", 1))
                self.assertEqual(self.app.planner.get(self.tid)["url"], RECEIPTS[key])
                self.visit(http.EDIT, form, 409)
                self.browser.assert_called_once()
                self.assertEqual(self.browser.call_args.args[1]["identity"], IDENTITY[key])

    def test_instagram_tag_only_changes_outgoing_caption_and_never_doubles(self):
        form = dict(self.connect("instagram"), public_tag=KW)
        self.send_photo(dict(form, content="文"*2192), 400)
        self.browser.assert_called_once()
        self.assertFalse(list(self.app.direct.root.glob("upload-*")))
        self.browser.return_value = dict(state="published", url=RECEIPTS["instagram"])
        self.send_photo(form)
        record = self.receipt()
        self.assertEqual((record["content"], record["public_tag"]), ("第一行\n第二行", KW))
        self.assertEqual(self.browser.call_args.args[2]["content"], "第一行\n第二行\n\n#" + KW)
        self.assertNotIn("tag", self.browser.call_args.args[2])

    def test_unsupported_site_rejects_injected_tag(self):
        form = self.connect("threads")
        self.assertNotIn('name="public_tag"', self.visit(self.editor))
        self.visit(http.EDIT, dict(form, public_tag=KW), 400)
        self.browser.assert_called_once()

    def test_instagram_upload_is_private_single_file_and_removed_on_completion(self):
        form = self.connect("instagram")
        html = self.visit(self.editor)
        self.assertIn('name="image"', html)
        self.assertIn('formenctype="multipart/form-data"', html)
        self.assertNotIn('name="media_url"', html)
        self.visit(http.EDIT, dict(form, _image="/tmp/photo.jpg"), 400)
        self.send_photo(dict(form, csrf="old"), 409)
        self.send_photo(form, 400, ("image", b"bad", "bad.jpg", "image/jpeg"))
        self.send_photo(form, 400, CLIP)
        self.assertFalse(list(self.app.direct.root.glob("upload-*")))
        seen = []

        def publish(root, account, payload, progress):
            file = payload["image_path"]
            seen.append((file.read_bytes(), file.stat().st_mode & 0o777))
            return dict(state="published", url=RECEIPTS["instagram"])

        self.browser.side_effect = publish
        self.send_photo(form)
        self.assertEqual(self.receipt()["state"], "published")
        self.assertEqual(seen, [(IMAGE[1], 0o600)])
        self.assertFalse(list(self.app.direct.root.glob("upload-*")))

    def test_wrong_file_or_receipt_is_never_accepted(self):
        form = self.connect("threads")
        self.send_photo(form, 400)
        self.assertFalse(list(self.app.direct.root.glob("upload-*")))
        self.browser.return_value = dict(state="published", url="https://www.threads.com/@different/post/abc")
        self.visit(http.EDIT, form)
        self.assertEqual(self.receipt()["state"], "pending")
        self.assertFalse(self.app.planner.get(self.tid)["url"])
        for key, url in (("facebook", "https://www.facebook.com/notme/posts/123"),
                         ("youtube", "https://www.youtube.com/watch?v=12345678901"),
                         ("instagram", "https://www.instagram.com/reel/abc/")):
            self.assertEqual(browser_receipt(key, url, IDENTITY[key]), "")

    def test_known_launch_failures_do_not_lock_account(self):
        form = self.connect("facebook")
        self.browser.side_effect = NotStarted("private-message")
        self.visit(http.EDIT, form)
        result = self.receipt()
        self.assertEqual(result["state"], "failed")
        self.assertNotIn("private-message", result["message"])
        self.assertIsNone(self.app.accounts.list("t")[0]["pending_task"])

