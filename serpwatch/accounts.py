"""客戶專屬的媒體帳號。登入與發文都以固定帳號與版本核對。"""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import time
import uuid
from datetime import datetime
from threading import Thread
from urllib.parse import urlencode

from . import account_auth, media_browser, direct
from .config import ConfigChangedError, active_keywords
from .plan import PLATFORMS as PLAN_PLATFORMS
from .publication_tags import supports_tag, valid_tag
from .media_platforms import BROWSER_PLATFORMS, BROWSER_PERMISSION, REQUIRES_PERMISSION, browser_permitted, valid_identity
from .publish_settings import get_channel, optional_channel

PLATFORMS = {p["id"]: p["name"] for p in sorted(PLAN_PLATFORMS, key=lambda p: p["id"] != "vocus")}
CHANGED = "帳號資料或登入狀態已變更，請重新整理後確認。"
DUPLICATE = "這位客戶已有相同的平台別名、帳號或發布位置，請檢查帳號清單。"


def _fields(form, platform, mode):
    if platform not in PLATFORMS or mode not in ("browser", "webhook", "api"):
        raise ValueError("請選擇媒體平台與登入方式。")
    if mode == "browser" and platform not in BROWSER_PLATFORMS:
        raise ValueError("請選擇支援獨立登入的平台。")
    def field(key):
        text = form.get(key, "").strip()
        if len(text) > 160 or re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", text):
            raise ValueError("欄位限 160 字以內，不可包含換行或控制字元。")
        return text
    alias = field("alias")
    salon, category, external = (field("salon"), field("category"), "") if mode == "browser" else (
        "", "", field("external_id"))
    if mode == "api":
        if platform not in direct.OAUTH:
            raise ValueError("這個平台需要已授權的發布流程。")
        if external and (platform not in ("facebook", "linkedin") or not re.fullmatch("[1-9][0-9]{0,24}", external)):
            raise ValueError("請填寫正確的數字專頁 ID 或留空。")
    if mode == "browser" and platform != "vocus" and (salon or category):
        raise ValueError("沙龍與分類僅適用方格子，請確認所選的平台。")
    if not alias or (mode == "webhook" and not external) or (mode == "browser" and platform == "vocus" and not salon):
        raise ValueError("請填寫帳號別名及完整沙龍名稱或外部帳號識別碼。")
    return alias, salon, category, external


def label(account):
    return " · ".join(filter(None, (account["alias"], account["salon"], account["category"],
                                   account["external_id"], account["identity"])))


def choice(account):
    return f'{account["id"]}-{account["version"]}'


def compatible(account, task):
    if task["platform"] and account["platform"] != task["platform"]:
        return False
    return account["mode"] == "webhook" or task["kind"] == "new"


class Accounts:
    def __init__(self, app):
        self.app = app
        self.conn = app.store.conn
        self.root = app.cfg.resolve(app.cfg.settings["db"]).parent / "media-profiles"
        self.confirmations = {}

    def _expire(self, cid):
        cutoff = int(time.time()) - 700
        if not self.conn.execute(
            "SELECT 1 FROM media_accounts WHERE client_id=? AND state='waiting' AND started_at<? LIMIT 1",
            (cid, cutoff)
        ).fetchone():
            return
        with self.conn:
            self.conn.execute(
                "UPDATE media_accounts SET state='failed',message='登入已逾時，請重新登入。',version=version+1 "
                "WHERE client_id=? AND state='waiting' AND started_at<?", (cid, cutoff))

    def list(self, cid):
        self._expire(cid)
        rows = self.conn.execute(
            "SELECT a.*, (SELECT p.task_id FROM task_publications p WHERE p.account_id=a.id AND p.state='pending' "
            "LIMIT 1) AS pending_task, (SELECT COUNT(*) FROM task_publications p WHERE p.account_id=a.id AND p.state='published') "
            "AS post_count, (SELECT p.task_id FROM task_publications p WHERE p.account_id=a.id AND p.state='published' "
            "ORDER BY p.updated_at DESC,p.task_id DESC LIMIT 1) AS last_task "
            "FROM media_accounts a WHERE a.client_id=? ORDER BY a.id DESC", (cid,))
        result = []
        rev = None
        for row in rows:
            info = dict(row)
            info["allow_confirm"] = (info["id"], info["version"]) in self.confirmations
            if info["mode"] == "webhook" and info["state"] == "connected":
                if rev is None:
                    rev = optional_channel(self.app.cfg, cid)["rev"]
                if not rev or info["channel_rev"] != rev:
                    info.update(state="unbound", message="發布設定已變更，請重新登入驗證。")
            if info["mode"] == "browser" and info["platform"] in REQUIRES_PERMISSION:
                info["permitted"] = browser_permitted(info)
            if info["state"] == "connected":
                try:
                    self._authorized(info)
                except (ValueError, OSError) as exc:
                    info.update(state="unbound", message=str(exc) if isinstance(exc, ValueError) else direct.AUTH_ERROR)
            for key in ("profile", "channel_rev", "started_at", "api_subject"):
                info.pop(key)
            result.append(info)
        return result

    def revision(self, cid):
        state = [(a["id"], a["version"], a["state"], a["message"], a["post_count"], a["allow_confirm"])
                 for a in self.list(cid)]
        return hashlib.sha256(str(state).encode()).hexdigest()[:20]

    def _get(self, cid, aid):
        if not str(aid).isdecimal() or len(str(aid)) > 18:
            raise ValueError("無效的帳號代號。")
        row = self.conn.execute("SELECT * FROM media_accounts WHERE id=? AND client_id=?", (int(aid), cid)).fetchone()
        if not row:
            raise ValueError("找不到此客戶的媒體帳號。")
        return dict(row)

    def _busy(self, account):
        return account["state"] == "waiting" or self.conn.execute(
            "SELECT 1 FROM task_publications WHERE account_id=? AND state='pending'", (account["id"],)).fetchone()

    def _authorized(self, account):
        if account["mode"] == "zernio":
            raise ValueError("舊版代發連線已停用。請重新選擇登入方式。")
        if account["mode"] == "api":
            self.app.direct.grant(account)
        elif account["mode"] == "browser":
            if account["platform"] not in direct.BROWSER_AUTO:
                raise ValueError("此帳號只有網站登入紀錄，請先連結發布授權。")
            if not browser_permitted(account):
                raise ValueError("請先編輯帳號，確認平台許可並重新登入。")
            if account["manual"] or not valid_identity(account["platform"], account["identity"]):
                raise ValueError("尚未核對發布身分，請重新登入驗證。")

    def select(self, task, value, channel, publishing):
        """禁止把已指定媒體帳號的任務靜默轉送到預設發布流程。"""
        cid = task["client_id"]
        if not value:
            if publishing and any(compatible(a, task) for a in self.list(cid)):
                raise ValueError("請先選擇已連結的媒體帳號。")
            return None
        account = self._get(cid, value.partition("-")[0])
        if not compatible(account, task):
            raise ValueError("帳號與任務平台或操作不符。")
        if value != choice(account):
            raise ConfigChangedError(CHANGED)
        if publishing:
            self._authorized(account)
            if account["state"] != "connected" or not account["identity"]:
                raise ValueError("請先登入並確認這個媒體帳號。")
            if account["mode"] == "webhook" and account["channel_rev"] != channel["rev"]:
                raise ConfigChangedError("發布設定已變更，請先重新登入驗證。")
            if self._busy(account):
                raise ValueError("此帳號還有待確認的發布工作，請先核對結果。")
        return account

    def _change(self, cid, form):
        action = form.get("action")
        if action == "create":
            platform, mode = form.get("platform"), form.get("mode")
            fields = _fields(form, platform, mode)
            rev = BROWSER_PERMISSION if (mode == "browser" and platform in REQUIRES_PERMISSION
                                         and form.get("browser_permit") == "1") else ""
            cur = self.conn.execute(
                "INSERT INTO media_accounts(client_id,platform,mode,profile,alias,salon,category,external_id,channel_rev) "
                "VALUES(?,?,?,?,?,?,?,?,?)", (cid, platform, mode, uuid.uuid4().hex, *fields, rev))
            return self._get(cid, cur.lastrowid)
        acc = self._get(cid, form.get("account_id"))
        if str(acc["version"]) != form.get("version"):
            raise ConfigChangedError(CHANGED)
        if self._busy(acc):
            raise ValueError("此帳號正在登入或有發布結果待確認，請稍後再操作。")
        if action in ("login", "authorize", "local_login") and acc["state"] != "disabled":
            if action == "login":
                return acc
            mode = "browser" if action == "local_login" else "api"
            if (acc["mode"] not in ("browser", "zernio") or acc["mode"] == mode
                    or acc["platform"] not in (direct.BROWSER_AUTO if mode == "browser" else direct.OAUTH)):
                raise ValueError("此帳號無法轉換授權方式。")
            rev = BROWSER_PERMISSION if (mode == "browser" and acc["platform"] in REQUIRES_PERMISSION
                                         and form.get("browser_permit") == "1") else ""
            self.conn.execute("UPDATE media_accounts SET mode=?,manual=0,identity='',verified_at='',"
                              "api_subject='',external_id='',channel_rev=?,state='unbound',version=version+1 WHERE id=?",
                              (mode, rev, acc["id"]))
            return self._get(cid, acc["id"])
        if action == "edit":
            if any(form.get(k, acc[k]) != acc[k] for k in ("mode", "platform")):
                raise ValueError("無法變更既有帳號的平台或登入方式。")
            fields = _fields(form, acc["platform"], acc["mode"])
            if acc["mode"] == "browser" and acc["platform"] in REQUIRES_PERMISSION:
                rev = BROWSER_PERMISSION if form.get("browser_permit") == "1" else ""
                if rev != acc["channel_rev"]:
                    acc.update(channel_rev=rev, state="disabled" if acc["state"] == "disabled" else "unbound",
                               verified_at="")
                    self.conn.execute("UPDATE media_accounts SET channel_rev=? WHERE id=?", (rev, acc["id"]))
            reset = fields[3] != acc["external_id"]
            if (reset or fields[1] != acc["salon"]) and self.conn.execute(
                "SELECT 1 FROM task_publications WHERE account_id=? LIMIT 1", (acc["id"],)
            ).fetchone():
                raise ValueError("此帳號已有草稿或發布紀錄。若要更換發布位置，請另建媒體帳號。")
            if reset and acc["mode"] == "api":
                self.app.direct.forget(acc)
                self.conn.execute("UPDATE media_accounts SET api_subject='' WHERE id=?", (acc["id"],))
            self.conn.execute(
                "UPDATE media_accounts SET alias=?, salon=?, category=?, external_id=?,version=version+1,"
                "identity=?,verified_at=?,state=?,message='' WHERE id=?",
                (*fields, "" if reset else acc["identity"], "" if reset else acc["verified_at"],
                 "unbound" if reset and acc["state"] != "disabled" else acc["state"], acc["id"]))
        elif action in ("enable", "disable") and (action == "enable") == (acc["state"] == "disabled"):
            if action == "disable" and acc["mode"] == "api":
                self.app.direct.forget(acc)
            self.conn.execute("UPDATE media_accounts SET state=?,message='',version=version+1 WHERE id=?",
                              ("unbound" if action == "enable" else "disabled", acc["id"]))
        else:
            raise ValueError("請先啟用帳號，並確認操作有效。")
        return acc

    def post(self, form):
        if not secrets.compare_digest(form.get("csrf", "").encode(), self.app.publisher.csrf.encode()):
            raise ConfigChangedError("頁面已過期，請重新開啟後再試。")
        cid, action = form.get("client"), form.get("action")
        params = {"client": cid}
        if form.get("task"):
            params["task"] = form["task"]
        with self.app.lock:
            self.app.refresh_config()
            if not self.app.publisher.context(form, settings=True):
                return None
            self._expire(cid)
            if action == "configure_app":
                if form.get("account_id"):
                    account = self._get(cid, form["account_id"])
                    if (account["platform"] != form.get("platform") or account["mode"] != "api"
                            or account["state"] == "disabled" or self._busy(account)
                            or str(account["version"]) != form.get("version")):
                        raise ConfigChangedError(CHANGED)
                self.app.direct.configure(form)
                if not form.get("account_id"):
                    return "/accounts?" + urlencode(dict(params, apps=form["platform"], msg="已儲存平台設定。"))
                action = "login"
                form = dict(form, action=action)
            if action == "cancel_oauth":
                account = self._get(cid, form.get("account_id"))
                if (account["mode"] != "api" or account["state"] != "waiting"
                        or str(account["version"]) != form.get("version")):
                    raise ConfigChangedError(CHANGED)
                self.app.direct.cancel(account)
                self._complete(account, "", "已取消，請重新登入。", retry=True)
                return "/accounts?" + urlencode(params)
            if action == "confirm":
                account = self._get(cid, form.get("account_id"))
                key = (account["id"], account["version"])
                if (account["state"] != "waiting" or form.get("version") != str(account["version"])
                        or key not in self.confirmations):
                    raise ConfigChangedError(CHANGED)
                self.confirmations.pop(key).finish()
                return "/accounts?" + urlencode(dict(params, login=account["id"]))
            if action == "compose":
                client = self.app.cfg.find(cid)
                title = form.get("headline", "").strip()
                keyword = form.get("keyword", "").strip()
                if not title or len(title) > 250 or (keyword and keyword not in active_keywords(client)):
                    raise ValueError("請填寫文章標題並選擇有效的關鍵字。")
                account = self.select({"client_id": cid, "kind": "new", "platform": ""},
                                      form.get("account_id", "") + "-" + form.get("version", ""),
                                      optional_channel(self.app.cfg, cid), True)
                # 只在本次撰寫的稿件預選單一標籤。發佈時仍以編輯器送回的明確選項為準。
                tag = keyword if supports_tag(account) and valid_tag(keyword) else ""
                tid = self.app.planner.add(client, "new", title, keyword, platform=account["platform"])
                self.app.publisher._store_content(tid, 0, title, "", account=account, public_tag=tag)
                return "/plan/publish?" + urlencode({"client": cid, "task": tid})
            try:
                with self.conn:
                    account = self._change(cid, form)
                    if action not in ("login", "authorize", "local_login") and not (action == "create" and form.get("login_now") == "1"):
                        params["msg"] = {"create": "已新增媒體帳號。", "edit": "已儲存帳號設定。",
                                         "enable": "已啟用，請重新登入。", "disable": "已停用，保留發布紀錄。"}[action]
                        return "/accounts?" + urlencode(params)
                    aid = account["id"]
                    if account["mode"] == "zernio":
                        raise ValueError("舊版代發已停用，請選擇新的登入方式。")
                    if account["mode"] == "browser" and not browser_permitted(account):
                        raise ValueError("請先確認已取得平台允許使用瀏覽器自動操作的許可。")
                    if account["mode"] == "api" and not self.app.direct.config(account["platform"]):
                        return "/accounts?" + urlencode(dict(params, apps=account["platform"], resume=aid))
                    self.conn.execute(
                        "UPDATE media_accounts SET state='waiting',version=version+1,started_at=?,message='' WHERE id=?",
                        (int(time.time()), aid))
                    account = self._get(cid, aid)
                    if account["mode"] == "api":
                        return self.app.direct.begin(account, params)
            except sqlite3.IntegrityError:
                raise ValueError(DUPLICATE) from None
        params["login"] = aid
        if account["mode"] == "browser":
            try:
                Thread(target=self._login, args=(account,), daemon=True).start()
            except RuntimeError:
                self._complete(account, "", "無法啟動登入，請稍後再試。")
        else:
            redirect = self._login(account)
            if redirect:
                return redirect
        return "/accounts?" + urlencode(params)

    def _progress(self, account, text):
        with self.app.lock, self.conn:
            if isinstance(text, media_browser.Session):
                if not BROWSER_PLATFORMS[account["platform"]].get("verified_login") and not account["identity"]:
                    self.confirmations[account["id"], account["version"]] = text
                return
            self.conn.execute("UPDATE media_accounts SET message=? WHERE id=? AND version=? AND state='waiting'",
                              (text, account["id"], account["version"]))

    def _login(self, account):
        identity, message, rev, redirect = "", "", "", ""
        manual = False
        try:
            if account["mode"] == "browser":
                result = media_browser.run(self.root, account, progress=lambda s: self._progress(account, s))
                rev = account["channel_rev"] if account["platform"] in REQUIRES_PERMISSION else ""
                candidate = result.get("identity", "")
                if result.get("state") == "connected" and valid_identity(account["platform"], candidate):
                    identity = candidate
                elif (result.get("state") == "manual" and not BROWSER_PLATFORMS[account["platform"]].get("verified_login")
                      and not account["identity"] and result.get("confirmed") is True):
                    manual = True
                else:
                    message = result.get("message") or "登入視窗已關閉或逾時，請重新登入。"
            else:
                channel = get_channel(self.app.cfg, account["client_id"])
                if not channel["endpoint"]:
                    raise ValueError("請先設定這位客戶的發布 Webhook，再點登入。")
                rev = channel["rev"]
                identity, redirect = account_auth.connect(channel, account)
                if redirect:
                    message = "完成授權後請再次點選登入，以核對帳號。"
            if identity and account["identity"] and identity != account["identity"]:
                identity, message = "", "與原綁定的登入身分不符。請使用原帳號或新增媒體帳號。"
        except ValueError as exc:
            identity = ""
            message = str(exc) if account["mode"] != "browser" else "無法啟動或驗證瀏覽器，請檢查 Node.js、Chrome 與 npm ci。"
        except (OSError, TypeError, RuntimeError):
            identity, message = "", "無法連線或開啟專屬瀏覽器，請稍後重新登入。"
        self._complete(account, identity, message, rev, bool(redirect), manual)
        return redirect

    def _complete(self, account, identity, message, rev="", retry=False, manual=False, subject=""):
        with self.app.lock, self.conn:
            where = (account["id"], account["version"])
            self.confirmations.pop(where, None)
            if identity or manual:
                try:
                    self.conn.execute(
                        "UPDATE media_accounts SET identity=?,state='connected',message='',channel_rev=?,"
                        "manual=?,verified_at=?,api_subject=?,version=version+1 WHERE id=? AND version=? AND state='waiting'",
                        (identity, rev, int(manual), "" if manual else datetime.now().isoformat(timespec="seconds"), subject, *where))
                    return
                except sqlite3.IntegrityError:
                    message = DUPLICATE
            self.conn.execute(
                "UPDATE media_accounts SET state=?,message=?,version=version+1 WHERE id=? AND version=? AND state='waiting'",
                ("unbound" if retry else "failed", message, *where))

