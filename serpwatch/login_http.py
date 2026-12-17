"""本機 HTTP 入口。密碼通過後的暫時 Cookie 只能用在驗證頁。"""
import hmac
import sqlite3
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, urlencode, urlsplit

from . import login_qr, web_login
from .direct import CALLBACK
from .login import LIMIT
from .ui import current_user

COOKIE = "sw_session"
LOGIN = "/login"
VERIFY = "/login/verify"
MESSAGES = {
    "create": "已建立營運帳號，首次登入時請本人綁定 Authenticator。",
    "disable": "已停用帳號並登出所有裝置。",
    "enable": "已啟用帳號。",
    "reset_mfa": "已重設驗證器，請本人重新登入並綁定。",
}


def _local_url(value):
    # 只回到同一工作台的 GET 頁面，不接受外部網址或帶協定的路徑。
    if (len(value) > 2048 or not value.startswith("/") or value.startswith("//") or "\\" in value
            or not value.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        return "/"
    if urlsplit(value).path in (LOGIN, VERIFY, "/logout", CALLBACK, "/publish/callback"):
        return "/"
    return value


def _field(query, key):
    return parse_qs(query).get(key, [""])[-1]


def _valid_csrf(session, form):
    return hmac.compare_digest(session["csrf"].encode(), form.get("csrf", "").encode())


class LoginGate:
    """只讓驗證完成的登入者進入原有頁面與表單處理流程。"""
    user = None
    new_cookie = None
    token = ""

    def end_headers(self):
        if self.new_cookie is not None:
            expiry = "" if self.new_cookie else "; Max-Age=0"
            self.send_header("Set-Cookie", f"{COOKIE}={self.new_cookie}; Path=/; HttpOnly; SameSite=Strict{expiry}")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.path.split("?")[0] in (LOGIN, VERIFY, "/users"):
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                             "script-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        super().end_headers()

    def _read_token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            return cookie[COOKIE].value if COOKIE in cookie else ""
        except CookieError:
            return ""

    def _auth_form(self):
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            raise ValueError
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= 16384:
            raise ValueError
        fields = parse_qs(self.rfile.read(size).decode(), keep_blank_values=True, max_num_fields=12)
        if any(len(v) != 1 for v in fields.values()):
            raise ValueError
        return {k: v[0] for k, v in fields.items()}

    def do_GET(self):
        self._dispatch(False)

    def do_POST(self):
        self._dispatch(True)

    def _dispatch(self, post):
        try:
            self._gate(post)
        except (sqlite3.Error, OSError):
            self._send(503, "工作台暫時無法使用，請稍後再試。".encode(), "text/plain; charset=utf-8")

    def _gate(self, post):
        u = urlsplit(self.path)
        # 平台回呼以各自的一次性 state 或工作權杖驗證，不能要求瀏覽器 Cookie。
        if not post and u.path == CALLBACK:
            return self._workbench_get()
        if post and u.path == "/publish/callback":
            return self._workbench_post()
        port = self.server.server_address[1]
        host = self.headers.get("Host", "").lower()
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return self._send(403, b"")
        if post and self.headers.get("Origin") != "http://" + host:
            return self._send(403, "請從本機工作台送出表單。".encode())

        self.token = self._read_token()
        self.user = self.auth.session(self.token)
        if u.path in (LOGIN, VERIFY):
            if self.user:
                return self._redirect("/")
            if post:
                try:
                    form = self._auth_form()
                except ValueError:
                    return self._send(400, b"")
                return self._login_post(u.path, form)
            return self._login_page(u)

        if not self.user:
            if (u.path in ("/accounts/status", "/domains/results", "/domains/builds")
                    or (u.path == "/plan/publish" and "version_only" in parse_qs(u.query, keep_blank_values=True))):
                return self._send(401, b'{"error":"login_required"}', "application/json")
            target = "/" if post else _local_url(self.path)
            return self._redirect(LOGIN if target == "/" else LOGIN + "?" + urlencode({"next": target}))

        context = current_user.set(self.user)
        try:
            if post and u.path in ("/logout", "/users"):
                try:
                    form = self._auth_form()
                except ValueError:
                    return self._send(400, b"")
                if not _valid_csrf(self.user, form):
                    return self._send(403, "表單已失效，請重新整理。".encode())
                if u.path == "/logout":
                    self.auth.logout(self.token)
                    self.new_cookie = ""
                    return self._redirect(LOGIN)
                return self._account_action(form)
            return self._workbench_post() if post else self._workbench_get()
        finally:
            current_user.reset(context)

    def _login_page(self, u):
        error = _field(u.query, "error")
        if u.path == LOGIN:
            problem = {"invalid": "帳號或密碼不正確。", "limit": LIMIT,
                       "expired": "登入已逾時，請重新輸入帳號與密碼。"}.get(error, "")
            if not self.auth.initialized():
                problem = "尚未設定超級管理員，請在本機執行 python3 -m serpwatch init-admin。"
            message = "密碼已變更，請使用新密碼登入。" if _field(u.query, "changed") == "1" else ""
            return self._send(200, web_login.login(error=problem, message=message,
                              next_url=_local_url(_field(u.query, "next"))))
        challenge = self.auth.session(self.token, pending=True)
        if not challenge:
            return self._redirect(LOGIN + "?error=expired")
        secret = qr = ""
        if challenge["setup"]:
            secret, uri = self.auth.provisioning(challenge)
            qr = login_qr.svg(uri)
        problem = "驗證碼錯誤、過期或已使用，請等下一組驗證碼再試。" if error == "code" else ""
        return self._send(200, web_login.login("setup" if secret else "verify", username=challenge["username"],
                                               secret=secret, qr=qr, csrf=challenge["csrf"], error=problem))

    def _login_post(self, path, form):
        if path == LOGIN:
            target = _local_url(form.get("next", "/"))
            try:
                self.new_cookie = self.auth.start(form.get("username", ""), form.get("password", ""), target)
            except ValueError as exc:
                return self._redirect(LOGIN + "?" + urlencode(dict(error="limit" if str(exc) == LIMIT else "invalid",
                                                                     next=target)))
            self.auth.logout(self.token)
            return self._redirect(VERIFY)
        challenge = self.auth.session(self.token, pending=True)
        if not challenge:
            return self._redirect(LOGIN + "?error=expired")
        if not _valid_csrf(challenge, form):
            return self._send(403, "驗證表單已失效。".encode())
        try:
            self.new_cookie, target = self.auth.verify(self.token, form.get("code", ""))
        except ValueError as exc:
            if str(exc) == LIMIT:
                self.auth.logout(self.token)
                self.new_cookie = ""
                return self._redirect(LOGIN + "?error=limit")
            return self._redirect(VERIFY + "?error=code")
        return self._redirect(target)

    def _users_page(self, error=""):
        users = self.auth.users() if self.user["role"] == "admin" else []
        message = MESSAGES.get(_field(urlsplit(self.path).query, "done"), "") if users else ""
        return web_login.manage(self.user, users, self.user["csrf"], error=error, message=message)

    def _account_action(self, form):
        try:
            self.auth.update(self.user, form)
        except PermissionError:
            return self._send(403, "無權執行這項帳號操作。".encode())
        except ValueError as exc:
            return self._form_error("/users", {}, self._users_page(error=str(exc)))
        if form["action"] == "password":
            self.auth.logout(self.token)
            self.new_cookie = ""
            return self._redirect(LOGIN + "?changed=1")
        return self._redirect("/users?done=" + form["action"])
