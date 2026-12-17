"""透過帳號管理表單測試客戶隔離與登入流程。只使用暫存資料庫及模擬的登入服務。"""
from unittest.mock import patch

from serpwatch.config import ConfigChangedError
from serpwatch.publish_settings import get_channel, save_channel
from serpwatch.web import App
from test_core import Base


BROWSER = dict(platform="vocus", mode="browser", alias="Editor", salon="品牌沙龍", category="專欄")
WEBHOOK = dict(platform="104", mode="webhook", alias="人資", external_id="hr-1")
PROFILE = "https://vocus.cc/user/editor"
LOGIN = "https://publish.example/login?state=one"


class AccountTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg.clients.append(dict(self.client, id="other", name="其他客戶"))
        self.cfg.save()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.accounts = self.app.accounts
        self.browser = self.mock_service("media_browser.run")
        self.browser.return_value = dict(state="connected", identity=PROFILE)
        self.connect = self.mock_service("account_auth.connect")
        self.connect.return_value = ("人資部", "")
        # 由測試決定登入何時完成，不啟動真正的背景執行緒。
        self.thread = self.mock_service("Thread")
        self.thread.return_value.start.side_effect = self.complete_login

    def mock_service(self, name):
        mock = patch("serpwatch.accounts." + name)
        self.addCleanup(mock.stop)
        return mock.start()

    def complete_login(self):
        job = self.thread.call_args.kwargs
        job["target"](*job["args"])

    def post(self, action, account=None, **fields):
        form = dict(client="t", csrf=self.app.publisher.csrf, action=action)
        if account:
            form.update(account_id=str(account["id"]), version=str(account["version"]))
        return self.accounts.post({**form, **fields})

    def latest(self):
        return self.accounts.list("t")[0]

    def channel(self, token="test-only-token"):
        save_channel(self.cfg, "t", dict(rev=get_channel(self.cfg, "t")["rev"],
                                         endpoint="https://publish.example/hook", token=token))

    def test_create_list_edit_and_revision_are_scoped_to_customer(self):
        initial = self.accounts.revision("t")
        url = self.post("create", **dict(BROWSER, alias="  Editor ", identity="偽造", state="connected"))
        self.assertTrue(url.startswith("/accounts?client=t"))
        created = self.latest()
        self.assertEqual((created["alias"], created["state"], created["identity"]), ("Editor", "unbound", ""))
        self.assertEqual((created["post_count"], created["last_task"]), (0, None))
        self.assertFalse({"profile", "channel_rev", "started_at"} & created.keys())
        rev = self.accounts.revision("t")
        self.assertNotEqual(initial, rev)
        self.assertEqual(self.accounts.revision("other"), initial)
        self.post("create", client="other", **BROWSER)
        self.assertEqual(self.accounts.revision("t"), rev)
        self.assertEqual(self.accounts.list("t"), [created])
        self.post("edit", created, alias="編輯二組", salon="新沙龍", category="近況")
        updated = self.latest()
        self.assertEqual((updated["alias"], updated["salon"], updated["category"]), ("編輯二組", "新沙龍", "近況"))
        self.assertEqual(updated["id"], created["id"])
        self.assertGreater(updated["version"], created["version"])
        self.assertNotEqual(self.accounts.revision("t"), rev)
        self.assertEqual(self.accounts.list("other")[0]["alias"], "Editor")
        self.browser.assert_not_called()
        self.connect.assert_not_called()

    def test_missing_or_invalid_csrf_never_starts_login_or_changes_accounts(self):
        form = dict(BROWSER, action="create", client="t", login_now="1")
        for fields in ({}, {"csrf": ""}, {"csrf": "過期"}):
            with self.subTest(fields=fields), self.assertRaises(ConfigChangedError):
                self.accounts.post({**form, **fields})
        self.assertEqual(self.accounts.list("t"), [])
        self.thread.assert_not_called()

    def test_wrong_customer_invalid_id_and_stale_version_are_rejected(self):
        self.assertIsNone(self.post("create", client="missing", **BROWSER))
        self.post("create", **BROWSER)
        account = self.latest()
        for action in ("login", "disable", "edit"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.post(action, account, client="other", **BROWSER)
        for aid in ("", "12x", "-1", "9" * 25):
            with self.subTest(aid=aid), self.assertRaises(ValueError):
                self.post("login", account, account_id=aid)
        self.post("edit", account, alias="新別名", salon="沙龍")
        for action in ("login", "disable", "edit"):
            with self.subTest(action=action), self.assertRaises(ConfigChangedError):
                self.post(action, account, **BROWSER)
        self.assertEqual(self.latest()["alias"], "新別名")
        self.assertEqual(self.latest()["state"], "unbound")
        self.thread.assert_not_called()

    def test_validate_fields_and_lock_existing_platform_and_mode(self):
        for fields in ({"alias": " "}, {"salon": ""}, {"category": "x" * 161}, {"alias": "a\nb"},
                       {"platform": "unknown"}, {"mode": "unknown"}, {"platform": "104"},
                       {"mode": "webhook", "external_id": ""}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.post("create", **{**BROWSER, **fields})
        self.assertEqual(self.accounts.list("t"), [])
        self.post("create", **BROWSER)
        account = self.latest()
        for fields in ({"platform": "104"}, {"mode": "webhook", "external_id": "hr"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.post("edit", account, **{**BROWSER, **fields})
        self.assertEqual(self.latest(), account)

    def test_duplicate_alias_or_external_account_rolls_back(self):
        self.post("create", **BROWSER)
        self.post("create", **WEBHOOK)
        before = self.accounts.list("t")
        for fields in (dict(BROWSER, alias="editor", salon="不同沙龍"), dict(WEBHOOK, alias="另一別名")):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.post("create", login_now="1", **fields)
        self.assertEqual(self.accounts.list("t"), before)
        self.connect.assert_not_called()
        self.thread.assert_not_called()
        self.post("create", client="other", **WEBHOOK)
        self.assertEqual(self.accounts.list("other")[0]["external_id"], "hr-1")

    def test_browser_relogin_preserves_original_identity_and_separate_profiles(self):
        url = self.post("create", login_now="1", **BROWSER)
        original = self.latest()
        self.assertIn(f'login={original["id"]}', url)
        self.assertEqual((original["state"], original["identity"]), ("connected", PROFILE))
        self.assertTrue(original["verified_at"])
        root, first = self.browser.call_args.args
        self.assertEqual(root, self.tmp / "media-profiles")
        self.browser.return_value = dict(state="connected", identity=PROFILE + "2")
        self.post("login", original)
        failed = self.latest()
        self.assertEqual((failed["state"], failed["identity"]), ("failed", PROFILE))
        self.assertIn("身分不符", failed["message"])
        self.assertEqual(first["profile"], self.browser.call_args.args[1]["profile"])
        self.post("create", login_now="1", **dict(BROWSER, alias="其他編輯"))
        self.assertNotEqual(first["profile"], self.browser.call_args.args[1]["profile"])
        self.assertEqual(self.latest()["identity"], PROFILE + "2")
        self.assertEqual(self.accounts.list("t")[1], failed)
        self.connect.assert_not_called()

    def test_duplicate_browser_identity_and_salon_cannot_connect_or_overwrite(self):
        self.post("create", login_now="1", **BROWSER)
        original = self.latest()
        self.post("create", login_now="1", **dict(BROWSER, alias="重複"))
        duplicate = self.latest()
        self.assertEqual((duplicate["state"], duplicate["identity"]), ("failed", ""))
        self.assertIn("已有相同", duplicate["message"])
        self.post("edit", duplicate, alias="另一沙龍", salon="第二沙龍")
        self.post("login", self.latest())
        second = self.latest()
        self.assertEqual(second["state"], "connected")
        with self.assertRaises(ValueError):
            self.post("edit", second, alias="另一沙龍", salon=original["salon"])
        self.assertEqual(self.accounts.list("t"), [second, original])

    def test_disable_then_enable_requires_new_login(self):
        self.post("create", login_now="1", **BROWSER)
        self.post("disable", self.latest())
        disabled = self.latest()
        self.assertEqual(disabled["state"], "disabled")
        for action in ("login", "disable"):
            with self.assertRaises(ValueError):
                self.post(action, disabled)
        self.post("enable", disabled)
        self.assertEqual(self.latest()["state"], "unbound")
        self.browser.assert_called_once()
        self.post("login", self.latest())
        self.assertEqual(self.latest()["state"], "connected")
        self.assertEqual(self.browser.call_count, 2)

    def test_waiting_account_is_locked_and_expired_worker_cannot_rebind_it(self):
        self.thread.return_value.start.side_effect = None
        clock = self.mock_service("time")
        clock.time.return_value = 1000
        self.post("create", login_now="1", **BROWSER)
        pending = self.latest()
        rev = self.accounts.revision("t")
        self.assertEqual(pending["state"], "waiting")
        for action in ("login", "edit", "disable"):
            with self.assertRaises(ValueError):
                self.post(action, pending, **BROWSER)
        clock.time.return_value = 1800
        self.assertNotEqual(rev, self.accounts.revision("t"))
        expired = self.latest()
        self.assertEqual(expired["state"], "failed")
        self.assertIn("逾時", expired["message"])
        self.complete_login()
        self.assertEqual(self.latest(), expired)

    def test_browser_failure_or_unverified_identity_never_binds(self):
        self.thread.return_value.start.side_effect = RuntimeError("private")
        self.post("create", login_now="1", **BROWSER)
        self.assertEqual(self.latest()["state"], "failed")
        self.thread.return_value.start.side_effect = self.complete_login
        self.browser.side_effect = [dict(state="connected", identity="https://untrusted.example/user/a"),
                                    ValueError("private"), OSError("private")]
        for _ in range(3):
            self.post("login", self.latest())
            account = self.latest()
            self.assertEqual((account["state"], account["identity"]), ("failed", ""))
            self.assertTrue(account["message"])
            self.assertNotIn("private", account["message"])

    def test_webhook_authorization_redirect_then_recheck_and_channel_change(self):
        self.channel()
        self.connect.side_effect = [("", LOGIN), ("人資部", "")]
        self.assertEqual(self.post("create", login_now="1", **WEBHOOK), LOGIN)
        pending = self.latest()
        self.assertEqual((pending["state"], pending["identity"]), ("unbound", ""))
        self.assertNotIn(LOGIN, repr(pending))
        channel, sent = self.connect.call_args.args
        self.assertEqual(channel, get_channel(self.cfg, "t"))
        self.assertEqual((sent["id"], sent["external_id"], sent["client_id"]), (pending["id"], "hr-1", "t"))
        self.post("login", pending)
        verified = self.latest()
        self.assertEqual((verified["state"], verified["identity"]), ("connected", "人資部"))
        self.assertNotIn(channel["token"], repr(verified))
        rev = self.accounts.revision("t")
        self.channel("new-token")
        self.assertNotEqual(rev, self.accounts.revision("t"))
        self.assertEqual(self.latest()["state"], "unbound")
        self.assertIn("重新登入", self.latest()["message"])
        self.thread.assert_not_called()

    def test_edit_external_id_resets_verification_but_rename_keeps_it(self):
        self.channel()
        self.post("create", login_now="1", **WEBHOOK)
        self.post("edit", self.latest(), alias="新別名", external_id="hr-1")
        self.assertEqual(self.latest()["state"], "connected")
        self.post("edit", self.latest(), alias="新別名", external_id="hr-2")
        changed = self.latest()
        self.assertEqual((changed["state"], changed["identity"], changed["verified_at"]), ("unbound", "", ""))
        self.connect.return_value = ("第二組", "")
        self.post("login", changed)
        self.assertEqual(self.latest()["identity"], "第二組")

    def test_rechecking_same_external_id_rejects_a_different_identity(self):
        self.channel()
        self.post("create", login_now="1", **WEBHOOK)
        previous = self.latest()
        self.connect.return_value = ("另一位使用者", "")
        self.post("login", previous)
        failed = self.latest()
        self.assertEqual((failed["state"], failed["identity"]), ("failed", previous["identity"]))
        self.assertIn("身分不符", failed["message"])

    def test_webhook_missing_settings_and_rejected_auth_can_be_retried(self):
        self.post("create", login_now="1", **WEBHOOK)
        self.assertEqual(self.latest()["state"], "failed")
        self.assertIn("Webhook", self.latest()["message"])
        self.connect.assert_not_called()
        self.channel()
        self.connect.side_effect = [ValueError("外部帳號識別碼不符"), ("人資部", "")]
        self.post("login", self.latest())
        self.assertEqual(self.latest()["state"], "failed")
        self.assertIn("識別碼不符", self.latest()["message"])
        self.post("login", self.latest())
        self.assertEqual(self.latest()["state"], "connected")
        self.assertEqual(self.latest()["message"], "")
