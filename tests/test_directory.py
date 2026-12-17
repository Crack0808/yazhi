"""以模擬資料驗證媒體帳號頁面，不啟動瀏覽器或連線到平台。"""
import re
import unittest
from html import escape
from types import SimpleNamespace

from serpwatch.accounts import PLATFORMS
from serpwatch import direct
from serpwatch.media_platforms import REQUIRES_PERMISSION
from serpwatch.web_accounts import render


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.app = SimpleNamespace(
            cfg=SimpleNamespace(clients=[dict(id="a", name="品牌甲"), dict(id="b", name="品牌乙")]),
            accounts=SimpleNamespace(list=lambda cid: self.rows if cid == "a" else [], revision=lambda cid: "rev"),
            publisher=SimpleNamespace(csrf="test-csrf"),
            planner=SimpleNamespace(get=lambda tid: dict(id=tid, client_id="a", platform="104", kind="new")),
        )

    def add(self, platform="104", **fields):
        row = dict(id=len(self.rows) + 1, version=5, platform=platform, mode="browser", alias="品牌編輯",
                   salon="", category="", external_id="", identity="", manual=0, state="waiting", allow_confirm=True,
                   post_count=0, last_task=None, profile="PRIVATE_PROFILE", channel_rev="PRIVATE_REVISION")
        row.update(fields)
        self.rows.append(row)
        return row

    def page(self, form=None, **query):
        return render(self.app, query, form=form).decode().split('<main class="frame" id="content">')[1].split("</main>")[0]

    def test_default_route_uses_publishing_permission_and_only_vocus_requires_salon(self):
        for key in PLATFORMS:
            with self.subTest(platform=key):
                html = self.page(new="1", platform=key)
                self.assertIn(f'<option value="{key}" selected', html)
                mode = direct.method(key)
                self.assertIn(f'<option value="{mode}" selected>', html)
                self.assertEqual('<details class="account-advanced" open>' in html, mode == "webhook")
                self.assertEqual('<fieldset data-mode="webhook" hidden disabled>' in html, mode != "webhook")
                self.assertEqual('<fieldset data-mode="browser" data-salon>' in html, key == "vocus")
                self.assertNotIn("zernio", html.lower())
                self.assertEqual('<fieldset data-mode="browser" data-permit>' in html, key in REQUIRES_PERMISSION)
                if key in REQUIRES_PERMISSION:
                    self.assertEqual(mode, "browser")
                    self.assertIn('name="browser_permit"', html)
                    self.assertIn("本機瀏覽器自動發布", html)
                if key == "github":
                    self.assertIn("公開 Gist", html)
                    self.assertEqual(mode, "browser")
                if key in direct.OAUTH:
                    self.assertIn(escape(direct.HINTS[key]), html)
                    self.assertIn("設定平台應用程式", html)
                self.assertNotIn("原站確認發布", html)
                self.assertNotIn('type="password"', html)

    def test_local_is_default_with_existing_apps_and_legacy_service_removed(self):
        self.app.direct = SimpleNamespace(config=lambda key: {"rev": "configured"})
        for key in ("vocus", "pixnet", "github", "facebook", "instagram", "threads", "youtube"):
            self.assertIn('<option value="browser" selected>', self.page(new="1", platform=key))
        for key in ("x", "linkedin"):
            self.assertIn('<option value="api" selected>', self.page(new="1", platform=key))
        self.assertNotIn("社群登入", self.page(social="1"))
        self.assertNotIn("zernio", self.page(social="1").lower())

    def test_webhook_keeps_advanced_fields_on_error(self):
        html = self.page(form=dict(action="create", mode="webhook", platform="vocus", external_id="x&y"))
        self.assertIn('<details class="account-advanced" open>', html)
        self.assertIn('<fieldset data-mode="webhook">', html)
        self.assertIn('<fieldset data-mode="browser" data-salon hidden disabled>', html)
        self.assertIn('name="external_id" value="x&amp;y"', html)

    def test_update_tasks_need_authorized_publishing_service(self):
        self.app.planner.get = lambda tid: dict(id=tid, client_id="a", platform="vocus", kind="boost")
        html = self.page(new="1", task="7")
        self.assertIn('<option value="webhook" selected>', html)
        self.assertIn("更新既有頁面需使用已授權的外部發布流程", html)
        self.assertNotIn("支援自動發文", html)

    def test_manual_login_disables_auto_for_blog_account(self):
        self.add("pixnet", state="connected", manual=1)
        for query in ({}, {"edit": "1"}, {"write": "1"}):
            html = self.page(**query)
            self.assertNotIn("write=1", html)
            self.assertNotIn("繼續撰寫", html)
            self.assertNotIn("支援自動發文", html)

    def test_confirmation_is_per_waiting_browser_account_and_preserves_task(self):
        self.add("vocus")
        self.add(mode="webhook")
        self.add(allow_confirm=False)
        self.add(state="connected", identity="已綁定")
        self.add("facebook")
        self.add("youtube")
        self.add("104")
        self.add("crunchbase")
        html = self.page(form=dict(task="7", action="confirm", account_id="6"))
        confirmations = [form for form in re.findall(r"<form .*?</form>", html) if 'value="confirm"' in form]
        self.assertEqual(len(confirmations), 2)
        for form, aid in zip(confirmations, [7, 8]):
            for key, value in dict(client="a", csrf="test-csrf", account_id=aid, version=5, task=7).items():
                self.assertIn(f'name="{key}" value="{value}"', form)
        self.assertIn("返回文章編輯器", html)
        self.assertNotIn("我已完成登入", self.page(client="b", task="7"))

    def test_manual_state_shows_actual_support_level_and_safe_compose_link(self):
        self.add("facebook", state="connected", manual=1, alias="<script>!", post_count=3,
                 last_task=8, verified_at="2026-12-14T11:00:00")
        html = self.page(login="1")
        self.assertIn("已手動確認", html)
        self.assertNotIn("已驗證", html)
        self.assertNotIn("支援自動發文", html)
        self.assertIn('value="login"', html)
        self.assertNotIn("確認本機登入許可", html)
        self.assertNotIn("write=1", html)
        self.assertIn("task=8#effects", html)
        self.assertNotIn("PRIVATE_", html)
        self.assertIn("&lt;script&gt;!", html)
        self.assertNotIn("繼續撰寫", self.page(write="1"))

    def test_verified_identity_takes_priority(self):
        self.add("facebook", state="connected", identity="公關部", manual=1)
        html = self.page()
        self.assertIn("已驗證", html)
        self.assertIn("公關部", html)
        self.assertNotIn("已手動確認", html)
