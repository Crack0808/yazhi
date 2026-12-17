"""以暫存 SQLite 跑媒體帳號表單、登入確認及任務選擇，不啟動 Chrome 或連線到外部服務。"""
import io
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from serpwatch import media_browser
from serpwatch.accounts import choice, compatible
from serpwatch.config import ConfigChangedError
from serpwatch.media_platforms import BROWSER_PLATFORMS
from serpwatch.publishing import publication
from serpwatch.web import App
from test_core import Base


PLATFORMS = ("104", "pixnet", "medium", "facebook", "instagram", "threads", "x", "linkedin",
             "youtube", "github", "press", "podcast", "crunchbase", "wikipedia")
BLOG = "https://writer.pixnet.net/blog"
POST = BLOG + "/posts/857885819120267828"


class BrowserAccountTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg.clients.append(dict(self.client, id="other", name="另一位客戶"))
        self.cfg.save()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.accounts = self.app.accounts
        self.run_browser = self.mock_service("media_browser.run")
        self.webhook = self.mock_service("account_auth.connect")
        self.webhook.side_effect = AssertionError("瀏覽器帳號不應呼叫 Webhook")
        self.thread = self.mock_service("Thread")
        self.thread.return_value.start.side_effect = self.start_worker

    def mock_service(self, name):
        service = patch("serpwatch.accounts." + name)
        self.addCleanup(service.stop)
        return service.start()

    def start_worker(self):
        # 讓測試在模擬的 progress 回呼期間提交真實表單，避免倚賴執行緒排程。
        worker = self.thread.call_args.kwargs
        worker["target"](*worker["args"])

    def post(self, action, account=None, **fields):
        form = dict(client="t", csrf=self.app.publisher.csrf, action=action)
        if account:
            form.update(account_id=str(account["id"]), version=str(account["version"]))
        return self.accounts.post({**form, **fields})

    def latest(self):
        return self.accounts.list("t")[0]

    def create(self, platform, **fields):
        self.post("create", mode="browser", platform=platform, alias="主帳號", **fields)
        return self.latest()

    def confirm_login(self, root, account, *, progress):
        self.assertEqual(root, self.tmp / "media-profiles")
        stream = io.StringIO()
        session = media_browser.Session(stream)
        progress("請完成登入")
        waiting = self.latest()
        self.assertEqual((waiting["id"], waiting["state"], waiting["message"]),
                         (account["id"], "waiting", "請完成登入"))
        self.assertFalse(waiting["allow_confirm"])
        before = self.accounts.revision("t")
        with self.assertRaises(ConfigChangedError):
            self.post("confirm", waiting)

        progress(session)
        self.assertTrue(self.latest()["allow_confirm"])
        self.assertNotEqual(self.accounts.revision("t"), before)
        with self.assertRaises(ValueError):
            self.post("confirm", waiting, client="other")
        with self.assertRaises(ConfigChangedError):
            self.post("confirm", waiting, version=str(waiting["version"] - 1))
        with self.assertRaises(ConfigChangedError):
            self.post("confirm", waiting, csrf="expired")
        self.assertFalse(session.confirmed)
        self.assertEqual(stream.getvalue(), "")

        redirect = self.post("confirm", waiting, identity=BLOG, verified_at="偽造")
        self.assertIn(f'login={waiting["id"]}', redirect)
        self.assertEqual(self.latest()["state"], "waiting")
        self.assertFalse(self.latest()["allow_confirm"])
        with self.assertRaises(ConfigChangedError):
            self.post("confirm", waiting)
        self.assertEqual(stream.getvalue(), "finish\n")
        self.assertTrue(session.confirmed)
        # 即使回覆夾帶貌似有效的身分，手動確認也不能將它寫成已驗證身分。
        return dict(state="manual", confirmed=session.confirmed, identity=BLOG)

    def test_all_fourteen_new_platforms_accept_an_alias_without_external_credentials(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                self.assertIn(platform, BROWSER_PLATFORMS)
                account = self.create(platform)
                self.assertEqual((account["mode"], account["platform"], account["alias"]),
                                 ("browser", platform, "主帳號"))
                self.assertEqual((account["state"], account["manual"], account["identity"]), ("unbound", 0, ""))
                self.assertEqual((account["salon"], account["category"], account["external_id"]), ("", "", ""))
        self.assertEqual(len(self.accounts.list("t")), len(PLATFORMS))
        self.assertEqual(self.accounts.list("other"), [])
        self.run_browser.assert_not_called()
        self.webhook.assert_not_called()

    def test_manual_login_is_scoped_to_one_window_and_never_grants_publish_access(self):
        self.run_browser.side_effect = self.confirm_login
        for platform in ("104", "pixnet"):
            with self.subTest(platform=platform):
                account = self.create(platform, login_now="1")
                self.assertEqual((account["state"], account["manual"]), ("unbound", 1))
                self.assertEqual((account["identity"], account["verified_at"]), ("", ""))
                self.assertFalse(account["allow_confirm"])
                task = dict(client_id="t", platform=platform, kind="new")
                with self.assertRaises(ValueError):
                    self.accounts.select(task, choice(account), {}, True)
                with self.assertRaises(ValueError):
                    self.post("compose", account, headline="未取得發布授權")
                with self.assertRaises(ConfigChangedError):
                    self.post("confirm", account)
        self.assertEqual(self.run_browser.call_count, 2)
        self.assertEqual(self.accounts.conn.execute("SELECT COUNT(*) FROM plan_tasks").fetchone()[0], 0)
        self.webhook.assert_not_called()

    def test_two_accounts_at_the_same_version_confirm_only_their_own_window(self):
        sessions = {}

        def overlapping(root, account, *, progress):
            session = media_browser.Session(io.StringIO())
            sessions[account["alias"]] = session
            progress(session)
            if account["alias"] == "主帳號":
                self.post("create", mode="browser", platform="104", alias="分部", login_now="1")
                branch, primary = self.accounts.list("t")
                self.assertEqual(branch["state"], "unbound")
                self.assertFalse(branch["allow_confirm"])
                self.assertTrue(primary["allow_confirm"])
                self.post("confirm", primary)
            else:
                branch, primary = self.accounts.list("t")
                self.assertEqual(primary["version"], branch["version"])
                self.post("confirm", branch)
                self.assertFalse(sessions["主帳號"].confirmed)
                self.assertEqual(sessions["主帳號"].stream.getvalue(), "")
            return dict(state="manual", confirmed=session.confirmed)

        self.run_browser.side_effect = overlapping
        self.create("104", login_now="1")
        self.assertEqual([row["state"] for row in self.accounts.list("t")], ["unbound", "unbound"])
        for session in sessions.values():
            self.assertEqual(session.stream.getvalue(), "finish\n")
        first, second = self.run_browser.call_args_list
        self.assertNotEqual(first.args[1]["profile"], second.args[1]["profile"])

    def test_unconfirmed_closed_or_failed_session_does_not_grant_access(self):
        def closed(root, account, *, progress):
            stream = io.StringIO()
            session = media_browser.Session(stream)
            progress(session)
            stream.close()
            self.post("confirm", self.latest())
            self.assertFalse(session.confirmed)
            return dict(state="manual", confirmed=session.confirmed)

        self.run_browser.side_effect = closed
        account = self.create("104", login_now="1")
        self.assertEqual(account["state"], "failed")
        self.run_browser.side_effect = [
            dict(state="manual"), dict(state="manual", confirmed="1"),
            dict(state="failed", message="請重新登入"), OSError("internal-detail"),
        ]
        for _ in range(4):
            self.post("login", self.latest())
            failed = self.latest()
            self.assertEqual((failed["state"], failed["identity"], failed["manual"]), ("failed", "", 0))
            self.assertFalse(failed["allow_confirm"])
            self.assertNotIn("internal-detail", failed["message"])
            with self.assertRaises(ValueError):
                self.accounts.select(dict(client_id="t", platform="104", kind="new"), choice(failed), {}, True)

    def test_verified_blog_requires_same_username_and_cannot_downgrade_to_manual(self):
        self.run_browser.side_effect = self.confirm_login
        manual = self.create("pixnet", login_now="1")
        self.run_browser.side_effect = None
        self.run_browser.return_value = dict(state="connected", identity=BLOG)
        self.post("login", manual)
        verified = self.latest()
        self.assertEqual((verified["state"], verified["manual"], verified["identity"]), ("connected", 0, BLOG))
        self.assertTrue(verified["verified_at"])
        self.assertEqual(self.accounts.select(dict(client_id="t", platform="pixnet", kind="new"),
                                              choice(verified), {}, True)["identity"], BLOG)
        self.post("login", verified)
        self.assertEqual(self.latest()["state"], "connected")
        self.assertEqual(self.run_browser.call_args.args[1]["identity"], BLOG)

        def downgrade(root, account, *, progress):
            session = media_browser.Session(io.StringIO())
            progress(session)
            self.assertFalse(self.latest()["allow_confirm"])
            with self.assertRaises(ConfigChangedError):
                self.post("confirm", self.latest())
            self.assertFalse(session.confirmed)
            return dict(state="manual", confirmed=True)

        for response in (dict(state="connected", identity="https://other.pixnet.net/blog"),
                         dict(state="connected", identity="https://medium.com/@writer"), downgrade):
            with self.subTest(response=response):
                self.run_browser.side_effect = response if callable(response) else None
                self.run_browser.return_value = response
                self.post("login", self.latest())
                failed = self.latest()
                self.assertEqual((failed["state"], failed["identity"], failed["manual"]), ("failed", BLOG, 0))
                self.assertFalse(failed["allow_confirm"])

    def test_verified_web_login_on_an_api_platform_needs_separate_publish_authorization(self):
        self.run_browser.return_value = dict(state="connected", identity="https://x.com/writer")
        old = self.create("x", login_now="1")
        self.assertEqual((old["state"], old["identity"]), ("unbound", "https://x.com/writer"))
        task = dict(client_id="t", platform="x", kind="new")
        with self.assertRaises(ValueError):
            self.accounts.select(task, choice(old), {}, True)
        self.run_browser.reset_mock()
        redirect = self.post("authorize", old)
        new = self.latest()
        self.assertEqual((new["id"], new["mode"], new["state"], new["identity"]), (old["id"], "api", "unbound", ""))
        self.assertEqual(parse_qs(urlsplit(redirect).query)["apps"], ["x"])
        with self.assertRaises(ValueError):
            self.accounts.select(task, choice(new), {}, True)
        self.run_browser.assert_not_called()
        self.webhook.assert_not_called()

    def test_verified_blog_supports_creation_only_and_does_not_require_a_webhook(self):
        self.run_browser.return_value = dict(state="connected", identity=BLOG)
        blog = self.create("pixnet", login_now="1")
        self.run_browser.reset_mock()
        new = dict(client_id="t", platform="pixnet", kind="new")
        self.assertTrue(compatible(blog, new))
        self.assertEqual(self.accounts.select(new, choice(blog), {}, True)["id"], blog["id"])
        with self.assertRaises(ValueError):
            self.accounts.select(new, "", {}, True)
        with self.assertRaises(ValueError):
            self.accounts.select(dict(new, client_id="other"), choice(blog), {}, True)
        redirect = self.post("compose", blog, headline="工作台測試")
        task_id = int(parse_qs(urlsplit(redirect).query)["task"][0])
        self.assertEqual(self.app.planner.get(task_id)["platform"], "pixnet")
        draft = publication(self.app.planner, task_id)
        self.assertEqual((draft["state"], draft["account_id"]), ("draft", blog["id"]))

        for task in (dict(new, platform="104"), dict(new, kind="boost", url=POST),
                     dict(new, kind="boost", url=POST.replace("writer", "stranger"))):
            self.assertFalse(compatible(blog, task))
            with self.assertRaises(ValueError):
                self.accounts.select(task, choice(blog), {}, True)
        self.run_browser.assert_not_called()
        self.webhook.assert_not_called()
