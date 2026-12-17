"""OAuth 應用程式共用一次設定。授權、身分和發文權限分別綁定到媒體帳號。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .config import ConfigChangedError
from .media_platforms import BROWSER_PLATFORMS
from .direct_http import APIError, request
from .publish_transport import valid_endpoint

CALLBACK = "/accounts/oauth/callback"
BROWSER_AUTO = frozenset(p for p, s in BROWSER_PLATFORMS.items() if s["capability"] == "auto")
HINTS = {
    "facebook": "發布到已授權的 Facebook 粉絲專頁，不支援個人動態。管理多個專頁時請指定專頁 ID。",
    "instagram": "使用 Instagram 專業帳號，附上可公開讀取的 HTTPS JPEG 圖片網址。標題和正文將作為說明。",
    "threads": "發布公開文字串文，標題與正文會合併。",
    "x": "發布公開文字貼文，標題與正文會合併。請留意字數和 API 額度。",
    "linkedin": "發布公開動態。預設以個人身分發文，填寫組織 ID 可授權公司專頁。",
    "github": "建立公開 Gist，標題為說明，正文存為 README.md。",
    "youtube": "選取影片上傳到已授權頻道，正文為影片說明。確認影片公開後開始追蹤。",
}
CONSOLES = {
    "github": "https://github.com/settings/developers",
    "youtube": "https://console.cloud.google.com/auth/clients",
    "x": "https://console.x.com/",
    "linkedin": "https://www.linkedin.com/developers/apps",
    **dict.fromkeys(("facebook", "instagram", "threads"), "https://developers.facebook.com/apps/"),
}
OAUTH = {
    "github": ("https://github.com/login/oauth/authorize", "https://github.com/login/oauth/access_token", "gist"),
    "youtube": ("https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token",
                "https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/youtube.upload"),
    "linkedin": ("https://www.linkedin.com/oauth/v2/authorization", "https://www.linkedin.com/oauth/v2/accessToken",
                 "openid profile w_member_social"),
    "x": ("https://x.com/i/oauth2/authorize", "https://api.x.com/2/oauth2/token",
          "tweet.read tweet.write users.read offline.access"),
    "facebook": ("https://www.facebook.com/v26.0/dialog/oauth", "https://graph.facebook.com/v26.0/oauth/access_token",
                 "pages_show_list pages_read_engagement pages_manage_posts"),
    "instagram": ("https://www.instagram.com/oauth/authorize", "https://api.instagram.com/oauth/access_token",
                  "instagram_business_basic instagram_business_content_publish"),
    "threads": ("https://threads.com/oauth/authorize", "https://graph.threads.com/oauth/access_token",
                "threads_basic threads_content_publish"),
}
META = {"instagram": "ig", "threads": "th"}
AUTH_ERROR = "授權失效或權限不足，請重新登入授權。"
EXPIRED = "登入連結已失效或已使用，請從媒體帳號重新登入。"


def adapter(platform):
    if platform in ("facebook", "threads", "instagram"):
        from . import direct_meta as provider
    elif platform == "youtube":
        from . import direct_youtube as provider
    elif platform in ("github", "x", "linkedin"):
        from . import direct_text as provider
    else:
        raise ValueError("此平台未接上官方發布介面。")
    return provider


def destination(platform):
    labels = {"youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook", "threads": "Threads",
              "x": "X", "github": "GitHub Gist", "linkedin": "LinkedIn"}
    return "官方 API · " + labels[platform]


def method(platform):
    if platform in BROWSER_AUTO:
        return "browser"
    return "api" if platform in OAUTH else "webhook"


def scopes(platform, target=""):
    if platform == "linkedin" and target:
        return "openid profile w_organization_social rw_organization_admin"
    return OAUTH[platform][2]


def _url64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _credentials(platform, cfg, fields):
    headers = {}
    client = cfg["client_id"]
    secret = cfg["client_secret"]
    if platform == "x" and secret:
        encoded = base64.b64encode(f"{client}:{secret}".encode()).decode()
        headers["Authorization"] = "Basic " + encoded
    else:
        fields["client_id"] = client
        if secret:
            fields["client_secret"] = secret
    url = OAUTH[platform][1]
    if platform == "facebook":
        return request("GET", url, params=fields)[0]
    return request("POST", url, form=fields, headers=headers)[0]


def _token(response):
    token = response.get("access_token")
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,8192}", token):
        raise APIError()
    return token


def _exchange(account, cfg, code, verifier):
    platform = account["platform"]
    params = {"code": code, "redirect_uri": cfg["redirect_uri"]}
    if platform != "facebook":
        params["grant_type"] = "authorization_code"
    if verifier:
        params["code_verifier"] = verifier
    response = _credentials(platform, cfg, params)
    if platform == "instagram" and isinstance(response.get("data"), list):
        rows = response["data"]
        if len(rows) != 1 or not isinstance(rows[0], dict):
            raise APIError()
        response = rows[0]
    scope = response.get("scope", response.get("permissions"))
    if scope is not None:
        allowed = set(re.split("[, ]+", scope)) if isinstance(scope, str) else set(scope)
        if set(scopes(platform, account["external_id"]).split()) - {"offline.access"} - allowed:
            raise APIError()
    token = _token(response)
    if platform == "facebook":
        response = _credentials(platform, cfg, {"grant_type": "fb_exchange_token", "fb_exchange_token": token})
    elif platform in META:
        response, _ = request("GET", f"https://graph.{platform}.com/access_token", params={
            "grant_type": META[platform] + "_exchange_token", "access_token": token,
            "client_secret": cfg["client_secret"]})
    return response


def _tokens(response, old=None):
    seconds = int(response.get("expires_in") or 0)
    refresh = response.get("refresh_token") or (old or {}).get("refresh", "")
    if not isinstance(refresh, str) or seconds < 0 or "error" in response:
        raise APIError()
    return {"token": _token(response), "refresh": refresh,
            "expires": int(time.time()) + seconds if seconds else 0}


class GrantStore:
    """與媒體資料庫分開的本機授權儲存，亦供規劃頁唯讀檢查。"""
    def __init__(self, cfg):
        self.root = cfg.resolve(cfg.settings["db"]).parent / "publishing-private"

    def _read(self, key):
        path = self.root / (key + ".json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (ValueError, RecursionError):
            raise ValueError("本機授權資料損壞，請重新設定。") from None
        if not isinstance(data, dict):
            raise ValueError("本機授權資料格式有誤。")
        return data

    def _save(self, key, data):
        if self.root.is_symlink():
            raise ValueError("授權資料夾不得為符號連結。")
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.root.chmod(0o700)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.root, delete=False) as out:
            try:
                json.dump(data, out)
                out.close()
                os.replace(out.name, self.root / (key + ".json"))
            finally:
                Path(out.name).unlink(missing_ok=True)

    def config(self, platform):
        if platform not in OAUTH:
            raise ValueError("請選擇支援直接授權的平台。")
        return self._read("app-" + platform)

    @staticmethod
    def _key(account):
        profile = account["profile"]
        if not re.fullmatch(r"[a-f0-9]{32}", profile):
            raise ValueError(AUTH_ERROR)
        return "grant-" + profile

    def forget(self, account):
        (self.root / (self._key(account) + ".json")).unlink(missing_ok=True)

    def grant(self, account):
        if account["mode"] != "api":
            raise ValueError(AUTH_ERROR)
        platform = account["platform"]
        cfg = self.config(platform)
        grant = self._read(self._key(account))
        if (not cfg or not grant.get("token") or grant.get("rev") != cfg["rev"]
                or (grant.get("expires") and grant["expires"] < time.time() and
                    (not grant.get("refresh") or platform in META))
                or account["channel_rev"] != cfg["rev"] or grant.get("platform") != platform
                or grant.get("account_id") != account["id"] or grant.get("client_id") != account["client_id"]
                or not account["api_subject"] or grant.get("subject") != account["api_subject"]
                or ((platform == "linkedin" or account["external_id"]) and grant.get("target") != account["external_id"])):
            raise ValueError(AUTH_ERROR)
        return cfg, grant


class Direct(GrantStore):
    def __init__(self, app):
        super().__init__(app.cfg)
        self.app = app
        self.pending = {}
        self.port = 8765

    def configure(self, form):
        platform = form.get("platform")
        old = self.config(platform)
        if old.get("rev", "") != form.get("app_rev", ""):
            raise ConfigChangedError("平台設定已更新，請重新載入。")
        client = form.get("app_id", "").strip()
        secret = form.get("app_secret", "").strip()
        redirect = form.get("redirect_uri", "").strip()
        if not valid_endpoint(redirect) or urlsplit(redirect).path != CALLBACK or "?" in redirect:
            raise ValueError("請使用下方的本機回呼位址或相同路徑的 HTTPS 回呼位址。")
        parsed = urlsplit(redirect)
        if parsed.scheme == "http" and parsed.port != self.port:
            raise ValueError("本機回呼連接埠須與工作台一致。")
        if old and client == old["client_id"] and not secret:
            secret = old["client_secret"]
        if not re.fullmatch(r"[!-~]{1,512}", client) or (platform != "x" and not secret) or not re.fullmatch(r"[!-~]{0,2048}", secret):
            raise ValueError("請填寫應用程式 ID 和密鑰。只有 X 公開用戶端可省略密鑰。")
        data = dict(client_id=client, client_secret=secret, redirect_uri=redirect)
        if all(old.get(k) == v for k, v in data.items()):
            return
        self._save("app-" + platform, dict(data, rev=secrets.token_hex(16)))

    def begin(self, account, params):
        platform = account["platform"]
        cfg = self.config(platform)
        if not cfg:
            raise ValueError("請先設定平台應用程式。")
        state = secrets.token_urlsafe(32)
        args = {"response_type": "code", "client_id": cfg["client_id"], "redirect_uri": cfg["redirect_uri"],
                "state": state, "scope": scopes(platform, account["external_id"])}
        verifier = ""
        if platform in ("x", "github", "youtube"):
            verifier = secrets.token_urlsafe(48)
            args.update(code_challenge_method="S256", code_challenge=_url64(hashlib.sha256(verifier.encode()).digest()))
        if platform == "youtube":
            args.update(access_type="offline", prompt="consent select_account")
        if platform in META or platform == "facebook":
            args["scope"] = args["scope"].replace(" ", ",")
        if platform == "instagram":
            args.update(enable_fb_login="0", force_authentication="1")
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
        self.pending[state] = (now + 600, account, params, cfg["rev"], verifier)
        return OAUTH[platform][0] + "?" + urlencode(args)

    def cancel(self, account):
        self.pending = {k: v for k, v in self.pending.items() if v[1]["id"] != account["id"]}

    def callback(self, query):
        with self.app.lock:
            session = self.pending.pop(query.get("state"), None)
            if not session:
                raise ValueError(EXPIRED)
            if session[0] <= time.monotonic():
                self.app.accounts._complete(session[1], "", EXPIRED)
                raise ValueError(EXPIRED)
            _, account, params, rev, verifier = session
            cid, aid, platform = account["client_id"], account["id"], account["platform"]
            cfg = self.config(platform)
            if self.app.accounts._get(cid, aid) != account or cfg.get("rev") != rev:
                self.app.accounts._complete(account, "", EXPIRED)
                raise ValueError(EXPIRED)
        message = "授權未完成，請核對應用程式設定、回呼網址和發布權限。"
        try:
            code = query.get("code")
            if not code or len(code) > 8192 or "error" in query:
                raise APIError()
            grant = _tokens(_exchange(account, cfg, code, verifier))
            try:
                identity = adapter(platform).identify(platform, grant["token"], account["external_id"])
            except ValueError as exc:
                message = str(exc)
                raise APIError() from None
            if account["api_subject"] and account["api_subject"] != identity["subject"]:
                message = "登入身分與原帳號不符。若要更換，請新增媒體帳號。"
                raise APIError()
            grant.update(identity, client_id=cid, account_id=aid, platform=platform, rev=rev)
            with self.app.lock:
                if self.app.accounts._get(cid, aid) != account or self.config(platform).get("rev") != rev:
                    raise APIError()
                if self.app.store.conn.execute(
                    "SELECT 1 FROM media_accounts WHERE client_id=? AND platform=? AND mode='api' AND id<>? "
                    "AND api_subject=? AND (platform<>'linkedin' OR external_id=?)",
                    (cid, platform, aid, grant["subject"], account["external_id"])
                ).fetchone():
                    message = "此客戶已綁定相同的發布帳號，請使用原有帳號。"
                    raise APIError()
                self._save(self._key(account), grant)
                self.app.accounts._complete(account, grant["identity"], "", rev, subject=grant["subject"])
        except (APIError, ValueError, TypeError, OSError, KeyError, OverflowError):
            self.app.accounts._complete(account, "", message)
        return "/accounts?" + urlencode(dict(params, login=aid))

    def publish(self, account, payload):
        platform = account["platform"]
        try:
            cfg, grant = self.grant(account)
            # 長效 Instagram / Threads 授權過期後無法續期，於最後一週內的發文前更新。
            window = 7 * 86400 if platform in META else 120
            if grant["expires"] and grant["expires"] <= time.time() + window:
                if platform in META:
                    response, _ = request("GET", f"https://graph.{platform}.com/refresh_access_token", params={
                        "grant_type": META[platform] + "_refresh_token", "access_token": grant["token"]})
                elif grant["refresh"]:
                    response = _credentials(platform, cfg, {"grant_type": "refresh_token",
                                                            "refresh_token": grant["refresh"]})
                else:
                    raise APIError()
                grant.update(_tokens(response, grant))
                self._save(self._key(account), grant)
        except (APIError, KeyError, TypeError, OSError, ValueError, OverflowError):
            return "failed", "", AUTH_ERROR
        return adapter(platform).publish(platform, grant, payload)
