"""使用暫存工作台與本機 HTTP 回音服務，攔截瀏覽器操作。"""
import json
import threading
import time
from unittest.mock import patch

import test_publishing as http
from serpwatch.accounts import choice
from serpwatch.publishing import publication
from test_core import Base, KW

LINK = "https://vocus.cc/article/6b0698b1fd8978000197ff49"
ACCOUNT = dict(platform="vocus", mode="browser", alias="編輯部", salon="品牌沙龍")


class MediaFlow(Base):
    server = http.PublishFlowTests.server
    visit = http.PublishFlowTests.visit
    connect = http.PublishFlowTests.connect
    form = http.PublishFlowTests.form
    callback = http.PublishFlowTests.callback

    def setUp(self):
        super().setUp()
        self.cfg.clients.append(dict(self.client, id="other", name="其他客戶"))
        self.cfg.save()
        self.app = http.App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.url = self.server(http.signed_in_handler(self.app))
        self.tid = self.app.planner.add(self.client, "new", "發布", keyword=KW, platform="vocus")
        self.editor = f"/plan/publish?client=t&task={self.tid}"
        self.endpoint = self.url + "/local"
        browser = patch("serpwatch.media_browser.run")
        self.browser = browser.start()
        self.addCleanup(browser.stop)
        self.browser.return_value = dict(state="connected", identity="https://vocus.cc/user/example")

    def create(self, **overrides):
        form = dict(http.hidden(self.visit("/accounts?client=t&new=1")), **ACCOUNT, login_now="1")
        form.update(overrides)
        self.visit("/accounts", form)
        for _ in range(100):
            with self.app.lock:
                a = self.app.accounts.list(form["client"])[0]
                if a["state"] != "waiting":
                    return a
            time.sleep(.01)
        self.fail("登入逾時")

    def receipt(self):
        for _ in range(100):
            with self.app.lock:
                if not self.app.publisher.inflight:
                    return publication(self.app.planner, self.tid)
            time.sleep(.01)
        self.fail("發布逾時")

    def test_login_draft_publish_and_track_without_webhook(self):
        acc = self.create()
        self.assertEqual(acc["state"], "connected")
        self.assertIn("revision", json.loads(self.visit("/accounts/status?client=t")))
        self.visit("/accounts/status?client=missing", code=404)
        self.assertIn("撰寫文章", self.visit("/accounts?client=t"))
        form = dict(self.form(), account_id=choice(acc))
        self.visit(http.EDIT, dict(form, action="draft"))
        self.assertIn(f'value="{choice(acc)}"', self.visit(self.editor))
        self.assertEqual(self.receipt()["account_id"], acc["id"])
        self.browser.return_value = dict(state="published", url=LINK)
        form = dict(self.form(), account_id=choice(acc))
        with patch("serpwatch.publishing.deliver") as webhook:
            self.visit(http.EDIT, form)
            record = self.receipt()
            webhook.assert_not_called()
        self.assertEqual(record["state"], "published")
        self.assertEqual(record["synced"], 1)
        self.assertEqual(self.app.planner.get(self.tid)["url"], LINK)
        self.assertIn("品牌沙龍", record["account_label"])
        self.assertIn("發布後成效", self.visit(self.editor))
        self.assertIn("#effects", self.visit("/plan?client=t"))
        self.assertIn("最近文章與效果", self.visit("/accounts?client=t"))
        self.assertEqual(self.app.accounts.list("t")[0]["post_count"], 1)
        self.visit(http.EDIT, form, 409)
        self.assertEqual(self.browser.call_count, 2)
        self.assertEqual(self.browser.call_args.args[2]["content"], "第一行\n第二行")

    def test_account_shortcut_creates_only_draft(self):
        a = self.create()
        page = self.visit("/accounts?client=t&write=" + str(a["id"]))
        form = dict(http.hidden(page), headline="新的文章", keyword=KW)
        editor = self.visit("/accounts", form)
        tid = int(http.hidden(editor)["task"])
        self.assertNotEqual(tid, self.tid)
        self.assertEqual(self.app.planner.get(tid)["keyword"], KW)
        draft = publication(self.app.planner, tid)
        self.assertEqual((draft["account_id"], draft["state"], draft["headline"]), (a["id"], "draft", "新的文章"))
        self.browser.assert_called_once()

    def test_selected_word_becomes_one_visible_vocus_tag_on_confirmed_publication(self):
        acc = self.create()
        login = self.visit("/accounts?client=t&login=" + str(acc["id"]))
        self.assertIn("選關鍵字並撰寫", login)
        page = self.visit("/accounts?client=t&write=" + str(acc["id"]))
        self.assertIn('data-tag-preview="vocus"', page)
        post = dict(http.hidden(page), headline="測試品牌的設計", keyword=KW)
        editor = self.visit("/accounts", post)
        self.tid = int(http.hidden(editor)["task"])
        self.editor = f"/plan/publish?client=t&task={self.tid}"
        self.assertIn(f'<option value="{KW}" selected>', editor)
        self.assertEqual(self.receipt()["public_tag"], KW)
        self.browser.assert_called_once()
        draft = dict(self.form(), account_id=choice(acc), public_tag=KW, action="draft")
        self.visit(http.EDIT, draft)
        self.assertIn(f'<option value="{KW}" selected>', self.visit(self.editor))
        self.browser.return_value = dict(state="published", url=LINK)
        publish = dict(self.form(), account_id=choice(acc), public_tag=KW)
        self.visit(http.EDIT, publish)
        self.assertEqual(self.receipt()["public_tag"], KW)
        self.assertEqual(self.browser.call_args.args[2]["tag"], KW)
        self.assertEqual(self.browser.call_args.args[2]["content"], "第一行\n第二行")
        self.assertIn(f"送出標籤</dt><dd>{KW}", self.visit(self.editor))
        self.visit(http.EDIT, publish, 409)
        self.assertEqual(self.browser.call_count, 2)

    def test_tag_can_be_removed_and_tracking_whole_client_does_not_publish_all_words(self):
        acc = self.create()
        page = self.visit("/accounts?client=t&write=" + str(acc["id"]))
        new = self.visit("/accounts", dict(http.hidden(page), headline="測試", keyword=""))
        self.assertEqual(publication(self.app.planner, int(http.hidden(new)["task"]))["public_tag"], "")
        self.visit(http.EDIT, dict(self.form(), account_id=choice(acc), public_tag=KW, action="draft"))
        form = dict(self.form(), account_id=choice(acc), public_tag="")
        error = self.visit(http.EDIT, dict(form, content=""), 400)
        self.assertNotIn(f'<option value="{KW}" selected>', error)
        self.browser.return_value = dict(state="published", url=LINK)
        self.visit(http.EDIT, form)
        self.assertEqual(self.receipt()["public_tag"], "")
        self.assertNotIn("tag", self.browser.call_args.args[2])
        self.assertEqual(self.app.planner.get(self.tid)["keyword"], KW)

    def test_unavailable_or_malformed_tag_cannot_trigger_any_publication(self):
        account = self.create()
        form = dict(self.form(), account_id=choice(account))
        for word in ("外部客戶", "#其他", "a b", "詞"*31, KW+"\n"):
            self.visit(http.EDIT, dict(form, public_tag=word), 400)
        self.cfg.client("t")["keywords"] = ["另一個詞"]
        self.cfg.save()
        self.visit(http.EDIT, dict(form, public_tag=KW), 400)
        self.browser.assert_called_once()
        self.assertEqual(self.receipt()["state"], "")

    def test_cross_customer_platform_stale_and_missing_choices_fail_closed(self):
        self.connect()
        first = self.create()
        other = self.create(client="other")
        second = self.create(alias="編輯二", salon="另一沙龍")
        self.create(mode="webhook", platform="104", external_id="x", login_now="0")
        wrong = self.app.accounts.list("t")[0]
        editor = self.visit(self.editor)
        self.assertNotIn(f'value="{choice(wrong)}"', editor)
        for pick in ("", choice(other), choice(wrong)):
            self.visit(http.EDIT, dict(self.form(), account_id=pick), 400)
        self.visit("/accounts", dict(action="disable", account_id=second["id"], version=second["version"],
                                     client="t", csrf=self.app.publisher.csrf))
        self.visit(http.EDIT, dict(self.form(), account_id=choice(second)), 409)
        self.visit(http.EDIT, dict(self.form(), account_id=choice(first), action="accounts"))
        self.assertEqual(self.receipt()["account_id"], first["id"])
        self.assertEqual(self.browser.call_count, 3)

    def test_missing_session_requires_login_again(self):
        acc = self.create()
        self.browser.return_value = dict(state="failed", message="重新登入", reauth=True)
        self.visit(http.EDIT, dict(self.form(), account_id=choice(acc)))
        self.assertEqual(self.receipt()["state"], "failed")
        self.assertEqual(self.app.accounts.list("t")[0]["state"], "failed")
        self.assertIn("重新登入", self.visit(self.editor))

    def test_busy_account_and_unconfirmed_post_lock_until_verified(self):
        a = self.create()
        started, release = threading.Event(), threading.Event()
        def delayed(root, account, article, progress):
            progress("正在確認")
            started.set()
            release.wait(3)
            return dict(state="published", url="https://vocus.cc/user/example")
        self.browser.side_effect = delayed
        form = dict(self.form(), account_id=choice(a))
        self.visit(http.EDIT, form)
        try:
            self.assertTrue(started.wait(2))
            page = self.visit(self.editor)
            self.assertIn("正在確認", page)
            self.assertNotIn('class="resolution"', page)
            self.assertNotIn("複製正文", page)
            version = publication(self.app.planner, self.tid)["version"]
            self.visit(http.EDIT, dict(form, version=version, action="resolve", checked="1", result_url=LINK), 400)
            self.visit("/accounts", dict(client="t", csrf=self.app.publisher.csrf, account_id=a["id"],
                                         version=a["version"], action="login"), 400)
            tid = self.app.planner.add(self.client, "new", "二", platform="vocus")
            fields = http.hidden(self.visit(f"/plan/publish?client=t&task={tid}"))
            self.visit(http.EDIT, {**form, **fields}, 400)
        finally:
            release.set()
            result = self.receipt()
        self.assertEqual(result["state"], "pending")
        form = dict(self.form(), action="resolve", checked="1")
        self.visit(http.EDIT, dict(form, result_url="https://example.org/"), 400)
        self.visit(http.EDIT, dict(form, result_url=LINK))
        self.assertEqual(self.receipt()["state"], "published")
        self.assertEqual(self.browser.call_count, 2)

    def test_webhook_receives_only_selected_account_and_never_the_profile(self):
        self.connect()
        with patch("serpwatch.account_auth.connect", return_value=("編輯部", "")):
            acc = self.create(mode="webhook", external_id="brand-1")
        with patch("serpwatch.publishing.deliver", return_value=("published", LINK, "完成")) as deliver:
            self.visit(http.EDIT, dict(self.form(), account_id=choice(acc)))
            payload = deliver.call_args.args[2]
        self.assertEqual((payload["account_id"], payload["identity"], payload["external_id"]),
                         (acc["id"], "編輯部", "brand-1"))
        self.assertNotIn("profile", payload)
        self.browser.assert_not_called()
        change = dict(client="t", csrf=self.app.publisher.csrf, account_id=acc["id"], version=acc["version"],
                      alias="編輯", action="edit", external_id="another")
        self.visit("/accounts", change, 400)

    def test_save_before_adding_an_account_and_return(self):
        result = self.visit(http.EDIT, dict(self.form(), action="add_account"))
        self.assertIn("新增媒體帳號", result)
        self.assertIn("返回文章編輯器", result)
        self.assertEqual(self.receipt()["content"], "第一行\n第二行")
        self.browser.assert_not_called()

    def test_profiles_are_private_even_when_reports_share_a_parent(self):
        self.app.cfg.settings["report_dir"] = str(self.tmp)
        root = self.app.accounts.root
        root.mkdir()
        (root / "private.txt").write_text("private")
        page = self.visit("/reports/media-profiles/private.txt", code=404)
        self.assertNotIn("private.txt", page)

    def legacy_account(self, platform, identity=""):
        # 遷移前已儲存的登入紀錄。直接建置舊資料，不讓測試意外觸發登入流程。
        conn = self.app.store.conn
        with conn:
            conn.execute(
                "INSERT INTO media_accounts(client_id, platform, alias, mode, profile, state, manual, identity) "
                "VALUES ('t', ?, '舊帳號', 'browser', ?, 'connected', ?, ?)",
                (platform, "a" * 32, int(not identity), identity))
        return self.app.accounts.list("t")[0]

    def select_task(self, platform, url=""):
        self.tid = self.app.planner.add(self.client, "boost" if url else "new", "公司介紹",
                                        keyword=KW, platform=platform, url=url)
        self.editor = f"/plan/publish?client=t&task={self.tid}"

    def assert_blocked(self, account):
        before = self.app.planner.get(self.tid)
        page = self.visit(self.editor)
        self.assertNotIn("開啟原站與稿件", page)
        self.assertNotIn("複製正文", page)
        self.assertNotIn('class="resolution"', page)
        form = dict(self.form(), account_id=choice(account))
        with patch("serpwatch.publishing.deliver") as hook, patch.object(self.app.direct, "publish") as api:
            self.visit(http.EDIT, form, 400)
            if before["kind"] == "new":
                self.visit(http.EDIT, dict(form, account_id=""), 400)
            self.visit(http.EDIT, dict(form, action="resolve", checked="1", result_url=LINK), 400)
            hook.assert_not_called()
            api.assert_not_called()
        self.browser.assert_not_called()
        self.assertEqual(self.receipt()["state"], "")
        self.assertEqual(self.app.planner.get(self.tid), before)
        self.assertEqual(self.app.accounts.list("t")[0]["post_count"], 0)

    def test_legacy_104_login_cannot_be_published_or_silently_routed_to_a_webhook(self):
        self.connect()
        account = self.legacy_account("104")
        self.assertEqual(account["state"], "unbound")
        self.select_task("104")
        self.assert_blocked(account)

    def test_verified_blog_cannot_update_an_existing_post_through_an_editor(self):
        account = self.legacy_account("pixnet", "https://writer.pixnet.net/blog")
        self.assertEqual(account["state"], "connected")
        self.select_task("pixnet", "https://writer.pixnet.net/blog/posts/123")
        self.assertNotIn(f'value="{choice(account)}"', self.visit(self.editor))
        self.assert_blocked(account)

    def test_existing_pending_104_post_can_be_reconciled_without_resubmitting(self):
        account = self.legacy_account("104")
        self.select_task("104")
        self.app.publisher._store_content(self.tid, 0, "標題", "已送出", request="legacy-pending",
                                          account=account, host="Chrome · vip.104.com.tw")
        company = "https://www.104.com.tw/company/abc123"
        page = self.visit(self.editor)
        self.assertIn("核對發布結果", page)
        self.assertNotIn("複製正文", page)
        form = dict(http.hidden(page), action="resolve", result_url=company)
        self.visit(http.EDIT, form, 400)
        self.visit(http.EDIT, dict(form, checked="1", result_url=LINK), 400)
        self.assertEqual(self.receipt()["state"], "pending")
        result = self.visit(http.EDIT, dict(form, checked="1", result_url=company + "?utm_source=share"))
        self.assertIn("發布後成效", result)
        self.assertEqual(self.receipt()["result_url"], company)
        self.assertEqual(self.app.planner.get(self.tid)["status"], "live")
        self.assertEqual(self.app.accounts.list("t")[0]["post_count"], 1)
        self.browser.assert_not_called()

    def test_browser_uses_matching_verified_pixnet_link_only(self):
        self.browser.return_value = dict(state="connected", identity="https://writer.pixnet.net/blog")
        a = self.create(platform="pixnet", salon="")
        self.tid = self.app.planner.add(self.client, "new", "新文章", platform="pixnet")
        self.editor = f"/plan/publish?client=t&task={self.tid}"
        form = dict(self.form(), account_id=choice(a))
        self.browser.return_value = dict(state="published", url="https://writer.pixnet.net/blog/posts/123")
        self.visit(http.EDIT, form)
        self.assertEqual(self.receipt()["state"], "published")
        self.assertTrue(self.app.planner.get(self.tid)["tracking"])

    def test_manual_blog_login_cannot_start_an_automated_publication(self):
        account = self.legacy_account("pixnet")
        self.assertEqual(account["state"], "unbound")
        self.select_task("pixnet")
        self.assert_blocked(account)

    def test_wrong_blog_receipt_stays_pending_until_the_verified_blog_url_is_confirmed(self):
        account = self.legacy_account("pixnet", "https://writer.pixnet.net/blog")
        self.select_task("pixnet")
        wrong = "https://other.pixnet.net/blog/posts/123"
        right = "https://writer.pixnet.net/blog/posts/123"
        self.browser.return_value = dict(state="published", url=wrong)
        self.visit(http.EDIT, dict(self.form(), account_id=choice(account)))
        self.assertEqual(self.receipt()["state"], "pending")
        self.assertFalse(self.app.planner.get(self.tid)["tracking"])
        form = dict(self.form(), action="resolve", checked="1")
        self.visit(http.EDIT, dict(form, result_url=wrong), 400)
        self.visit(http.EDIT, dict(form, result_url=right))
        self.assertEqual(self.receipt()["result_url"], right)
        self.assertTrue(self.app.planner.get(self.tid)["tracking"])
        self.browser.assert_called_once()
