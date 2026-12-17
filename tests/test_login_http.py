"""以隔離工作台、真實 HTTP 請求與獨立產生的驗證碼測試登入及角色權限。"""
import base64
import hmac
import re
import time
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlencode, urlsplit

from serpwatch.login import WorkbenchAuth
from serpwatch.web import App, make_handler
from test_core import Base


def totp(secret, offset=0):
    counter = (int(time.time()) // 30 + offset).to_bytes(8, "big")
    digest = hmac.digest(base64.b32decode(secret), counter, "sha1")
    pos = digest[-1] & 15
    truncated = int.from_bytes(digest[pos:pos + 4], "big") & 0x7fffffff
    return f"{truncated % 1000000:06d}"


def field(page, name):
    return re.search(r'name="' + name + r'" value="([^"]+)"', page).group(1)


class Browser:
    """保留每個瀏覽器的 Cookie，不自動跟隨轉址。"""

    def __init__(self, test, cookies=None):
        self.test = test
        self.address = test.server.server_address
        self.cookies = dict(cookies or {})

    def request(self, path, form=None, status=200, **headers):
        # 使用與實際登入相同的密碼雜湊成本，保留並行測試時的運算時間。
        conn = HTTPConnection(*self.address, timeout=45)
        try:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            if form is None:
                conn.request("GET", path, headers=headers)
            else:
                headers.setdefault("Origin", "http://%s:%d" % self.address)
                headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
                conn.request("POST", path, form if isinstance(form, bytes) else urlencode(form), headers)
            response = conn.getresponse()
            if response.status == 303:
                self.test.assertEqual(response.getheader("Content-Length"), "0")
            page = response.read().decode()
            self.test.assertEqual(response.status, status, path)
            self.location = response.getheader("Location", "")
            for raw in response.headers.get_all("Set-Cookie", []):
                for name, cookie in SimpleCookie(raw).items():
                    if not cookie.value or cookie["max-age"] == "0":
                        self.cookies.pop(name, None)
                    else:
                        self.test.assertTrue(cookie["httponly"])
                        self.test.assertIn(cookie["samesite"].lower(), ("strict", "lax"))
                        self.cookies[name] = cookie.value
            return page
        finally:
            conn.close()

    def password(self, username, password, target="/"):
        self.request("/login", dict(username=username, password=password, next=target), 303)
        self.test.assertEqual(urlsplit(self.location).path, "/login/verify")
        self.test.assertTrue(self.cookies)
        return self.request("/login/verify")

    def enroll(self, username="manager", password="temp-password", target="/", expected=None):
        page = self.password(username, password, target)
        secret = re.search(r'<code dir="ltr">([A-Z2-7]+)</code>', page).group(1)
        code = totp(secret)
        pending = dict(self.cookies)
        self.request("/login/verify", dict(csrf=field(page, "csrf"), code=code), 303)
        self.test.assertEqual(self.location, expected or target)
        self.test.assertTrue(self.cookies)
        self.test.assertNotEqual(self.cookies, pending)
        return secret, code

    def users(self, action, status=303, **fields):
        csrf = field(self.request("/users"), "csrf")
        self.request("/users", dict(action=action, csrf=csrf, **fields), status)


class LoginHTTPTests(Base):
    def setUp(self):
        super().setUp()
        WorkbenchAuth(self.cfg).initialize("manager", "temp-password")
        app = App(self.cfg)
        self.addCleanup(app.store.conn.close)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.admin = Browser(self)

    def test_all_views_and_mutations_require_both_factors(self):
        directory = self.tmp / "reports"
        directory.mkdir(exist_ok=True)
        (directory / "index.html").write_text("private-report", encoding="utf-8")
        client = self.admin
        self.assertIn('action="/login"', client.request("/login"))
        original = self.cfg_path.read_bytes()
        for stage in ("anonymous", "pending"):
            if stage == "pending":
                page = client.password("manager", "temp-password")
            for path in ("/", "/users", "/clients", "/plan/hosts", "/accounts", "/domains",
                         "/domains/serpwatch-site.zip", "/reports/index.html"):
                with self.subTest(stage=stage, path=path):
                    client.request(path, status=303)
                    self.assertEqual(urlsplit(client.location).path, "/login")
            for path in ("/accounts/status?client=t", "/domains/results?client=t",
                         "/domains/builds?client=t", "/plan/publish?client=t&version_only=2"):
                client.request(path, status=401)
            client.request("/clients", dict(action="create", name="未授權"), 303)
            self.assertEqual(self.cfg_path.read_bytes(), original)
        secret = re.search(r'<code dir="ltr">([A-Z2-7]+)</code>', page).group(1)
        client.request("/login/verify", dict(csrf="forged", code=totp(secret)), 403)
        client.request("/users", status=303)

    def test_return_path_logout_and_replay(self):
        client = self.admin
        secret, code = client.enroll(target="/clients?client=t")
        self.assertIn("工作台帳號", client.request("/clients?client=t"))
        old = Browser(self, client.cookies)
        csrf = field(client.request("/users"), "csrf")
        client.request("/logout", dict(csrf="forged"), 403)
        client.request("/logout", dict(csrf=csrf), 303)
        old.request("/users", status=303)
        page = client.password("manager", "temp-password")
        self.assertNotIn(secret, page)
        self.assertNotIn('<code dir="ltr">', page)
        client.request("/login/verify", dict(csrf=field(page, "csrf"), code=code), 303)
        self.assertEqual(client.location, "/login/verify?error=code")
        client.request("/users", status=303)

    def test_external_return_path_and_password_change(self):
        client = self.admin
        secret, _ = client.enroll(target="//other.example/", expected="/")
        previous = Browser(self, client.cookies)
        client.users("password", current_password="temp-password", new_password="replacement-password")
        previous.request("/users", status=303)
        client.request("/login", dict(username="manager", password="temp-password"), 303)
        self.assertEqual(urlsplit(client.location).path, "/login")
        page = client.password("manager", "replacement-password")
        self.assertNotIn('<code dir="ltr">', page)
        # 使用容許的下一時段，避免等候 30 秒或重用上次驗證碼。
        client.request("/login/verify", dict(csrf=field(page, "csrf"), code=totp(secret, 1)), 303)
        self.assertEqual(client.location, "/")
        self.assertIn("工作台帳號", client.request("/users"))

    def operator(self):
        self.admin.enroll()
        self.admin.users("create", username="editor", password="editor-password", role="admin")
        page = self.admin.request("/users")
        self.assertIn("<strong>editor</strong>", page)
        editor = Browser(self)
        editor.enroll("editor", "editor-password")
        return editor, field(page, "user_id")

    def test_operator_has_business_access_but_cannot_manage_logins(self):
        editor, uid = self.operator()
        page = editor.request("/users")
        self.assertIn("帳號安全", page)
        self.assertNotIn("新增營運帳號", page)
        for path in ("/", "/clients", "/accounts", "/plan", "/domains", "/plan/hosts"):
            editor.request(path)
        editor.request("/clients", dict(action="create", name="新客戶", new_id="brand"), 303)
        self.assertIn("新客戶", editor.request("/clients?client=brand"))
        editor.users("create", 403, username="forbidden", password="other-password", role="admin")
        for action in ("disable", "enable", "reset_mfa"):
            editor.users(action, 403, user_id=uid)
        self.assertNotIn("<strong>forbidden</strong>", self.admin.request("/users"))
        editor.request("/users")

    def test_disable_reenable_and_reset_invalidate_sessions(self):
        editor, uid = self.operator()
        previous = Browser(self, editor.cookies)
        self.admin.users("disable", user_id=uid)
        editor.request("/", status=303)
        self.admin.users("enable", user_id=uid)
        previous.request("/", status=303)
        self.admin.users("reset_mfa", user_id=uid)
        editor.enroll("editor", "editor-password")
        self.admin.users("reset_mfa", user_id=uid)
        editor.request("/", status=303)

    def test_origin_csrf_and_callback_boundaries(self):
        client = self.admin
        client.request("/login", dict(username="manager", password="temp-password"), 403,
                       Origin="https://other.example")
        client.request("/publish/callback", b"{}", 403, **{"Content-Type": "application/json"})
        client.request("/accounts/oauth/callback?state=invalid", status=303)
        self.assertEqual(urlsplit(client.location).path, "/accounts")
        client.enroll()
        fields = dict(action="create", username="blocked", password="other-password")
        client.request("/users", dict(fields, csrf="forged"), 403)
        csrf = field(client.request("/users"), "csrf")
        client.request("/users", dict(fields, csrf=csrf), 403, Origin="https://other.example")
        self.assertNotIn("<strong>blocked</strong>", client.request("/users"))
