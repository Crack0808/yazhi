"""任務發布。先保留唯一請求，再交給帳號或 Webhook，收到確定回執才寫入追蹤。"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from . import media_browser, direct
from .accounts import label
from .media_platforms import browser_destination, browser_receipt, public_url
from .config import ConfigChangedError
from .publication_tags import checked_tag, instagram_content
from .publish_settings import get_channel, optional_channel
from .publish_transport import deliver, valid_result_url

LABELS = {"draft": "草稿", "pending": "等待確認", "published": "已發布", "uploaded": "已上傳", "failed": "發布失敗"}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def task_revision(task: dict) -> str:
    fields = ("id", "client_id", "title", "platform", "keyword", "kind", "status", "url")
    return _digest(json.dumps([task[k] for k in fields]))[:20]


def publication(planner, tid: int) -> dict:
    row = planner.conn.execute("SELECT * FROM task_publications WHERE task_id=?", (tid,)).fetchone()
    return dict(row) if row else dict(version=0, headline="", content="", public_tag="", state="", message="", result_url="")


def blocked_reason(task: dict) -> str:
    if task["status"] not in ("todo", "doing"):
        return "只有待辦或進行中的任務可以發布。"
    if task["kind"] == "boost":
        if not valid_result_url(task["url"]):
            return "請先在任務中填寫要更新的完整網址。"
    elif task["url"]:
        return "這個任務已有網址。如要發布另一篇內容，請建立新任務。"
    return ""


class Publisher:
    def __init__(self, app):
        self.app = app
        self.planner = app.planner
        self.conn = app.store.conn
        self.csrf = secrets.token_urlsafe(32)
        self.inflight = set()

    def context(self, params: dict, settings: bool = False):
        client = self.app.cfg.find(params.get("client"))
        if not client:
            return None
        if "case_id" in params:
            case_id = params["case_id"]
            if not case_id.isdecimal() or len(case_id) > 18:
                return None
            case = self.planner.cases.get(int(case_id))
            if not case or case["client_id"] != client["id"]:
                return None
        task = None
        if not settings or "task" in params:
            raw = params.get("task", "")
            if not raw.isdecimal() or len(raw) > 18:
                return None
            task = self.planner.get(int(raw))
            if not task or task["client_id"] != client["id"]:
                return None
        return client, task

    def _store_content(self, tid, version, headline, content, request=None, secret="", host="", account=None,
                       media_url="", public_tag=""):
        # 利用版本條件防止重複點擊或兩個頁籤同時發出同一任務。
        values = (headline, content, "pending" if request else "draft", request,
                  _digest(secret) if secret else "", host, _now(),
                  account["id"] if account else None, label(account) if account else "", media_url, public_tag)
        with self.conn:
            if version:
                cur = self.conn.execute(
                    "UPDATE task_publications SET version=version+1,headline=?,content=?,state=?,request_id=?,"
                    "callback_hash=?,destination=?,updated_at=?,account_id=?,account_label=?,media_url=?,public_tag=?,message='' "
                    "WHERE task_id=? AND version=? "
                    "AND state IN ('draft','failed')", (*values, tid, version))
            else:
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO task_publications (task_id,version,headline,content,state,request_id,"
                    "callback_hash,destination,updated_at,account_id,account_label,media_url,public_tag) "
                    "VALUES (?,1,?,?,?,?,?,?,?,?,?,?,?)", (tid, *values))
            if cur.rowcount != 1:
                raise ConfigChangedError("這份內容已變更，請重新開啟任務確認最新狀態。")

    def _prepare(self, client: dict, task: dict, form: dict):
        tid = task["id"]
        record = publication(self.planner, tid)
        if form.get("version") != str(record["version"]) or form.get("task_rev") != task_revision(task):
            raise ConfigChangedError("任務內容或狀態已變更，本次未送出。請重新開啟任務確認。")
        action = form.get("action")
        rid = record.get("request_id")
        if rid in self.inflight:
            raise ValueError("發布系統正在處理請求，請稍後再試。")
        if action == "sync" and record["state"] == "published" and not record["synced"]:
            self._sync(tid)
            return None
        if action in ("resolve", "not_sent") and record["state"] == "pending":
            if form.get("checked") != "1":
                raise ValueError("請等候傳送結束，並先至發布系統確認實際結果。")
            if action == "resolve":
                url = form.get("result_url", "").strip()
                if not valid_result_url(url):
                    raise ValueError("請填寫完整的內容網址。")
                if record.get("account_id"):
                    account = self.app.accounts._get(client["id"], record["account_id"])
                    if account["mode"] in ("browser", "api", "zernio"):
                        owner = account["identity"] if account["mode"] == "browser" else ""
                        url = (browser_receipt if owner else public_url)(account["platform"], url, owner)
                        if not url:
                            raise ValueError("請填入此平台的公開內容網址，並核對發布帳號。登入頁與後台連結不能追蹤。")
                        if task["kind"] == "boost" and url != public_url(account["platform"], task["url"], account["identity"]):
                            raise ValueError("更新既有頁面時，請回填原始的公開網址。")
                self._finish(record["request_id"], "published", url, "已人工核對上線網址。")
            else:
                if form.get("result_url", "").strip():
                    raise ValueError("已填入網址，請先確認是否已發布。")
                self._finish(record["request_id"], "failed", "", "已人工確認未發布，可重新送出。")
            return None
        if action not in ("draft", "publish") or record["state"] not in ("", "draft", "failed"):
            raise ValueError("無法重複發布，請先檢查任務狀態。")
        headline = form.get("headline", "").strip()
        content = form.get("content", "").replace("\r\n", "\n").strip()
        channel = optional_channel(self.app.cfg, client["id"])
        account = self.app.accounts.select(task, form.get("account_id", ""), channel, action == "publish")
        tag = checked_tag(form.get("public_tag", ""), account, client, task)
        api = bool(account and account["mode"] == "api")
        browser = bool(account and account["mode"] == "browser")
        picture = browser and account["platform"] == "instagram"
        if "_image" in form and (not picture or action != "publish"):
            raise ValueError("本機圖片只能透過 Instagram 瀏覽器帳號發布。")
        media_url = form.get("media_url", "").strip()
        if media_url and (len(media_url) > 4096 or not api or account["platform"] != "instagram"):
            raise ValueError("圖片網址僅限 Instagram 帳號，最多 4096 字元。")
        if "_video" in form and (not api or account["platform"] != "youtube" or action != "publish"):
            raise ValueError("影片僅能上傳到已授權的 YouTube 頻道。")
        if action == "draft":
            self._store_content(tid, record["version"], headline, content, account=account, media_url=media_url,
                                public_tag=tag)
            return None
        if not headline or not content:
            raise ValueError("發布前請填寫標題與正文。")
        reason = blocked_reason(task)
        if reason:
            raise ValueError(reason)
        if not browser and not api and (not channel["endpoint"] or form.get("channel_rev") != channel["rev"]):
            raise ConfigChangedError("發布設定尚未完成或已變更。請重新確認此客戶的發布目的地。")
        request_id = uuid.uuid4().hex
        payload = {
            "event": "task.publish", "request_id": request_id,
            "client_id": client["id"], "client_name": client["name"], "task_id": tid,
            "platform": account["platform"] if account else task["platform"], "keyword": task["keyword"],
            "operation": "update" if task["kind"] == "boost" else "create",
            "target_url": task["url"], "title": headline, "content": content,
        }
        if tag:
            if account["platform"] == "instagram":
                payload["content"] = instagram_content(headline, content, tag)
            else:
                payload["tag"] = tag
        secret = ""
        if api:
            platform = account["platform"]
            if platform == "instagram":
                if not media_url.startswith("https://") or not valid_result_url(media_url):
                    raise ValueError("請附上可公開讀取的 HTTPS JPEG 圖片網址。")
                payload["media_url"] = media_url
            if platform == "youtube":
                video = form.get("_video")
                if not isinstance(video, Path) or video.parent != self.app.direct.root:
                    raise ValueError("請選擇要發布的影片。")
                if form.get("video_confirm") != "1":
                    raise ValueError("請確認影片符合 YouTube 社群規範。")
                payload.update(video_path=video, video_privacy=form.get("video_privacy", "public"))
                for key in ("made_for_kids", "contains_synthetic_media"):
                    if form.get(key) in ("0", "1"):
                        payload[key] = form[key] == "1"
            self._store_content(tid, record["version"], headline, content, request_id,
                                host=direct.destination(platform),
                                account=account, media_url=media_url, public_tag=tag)
            self.inflight.add(request_id)
            return account, payload
        if browser:
            limit = {"threads": 500, "instagram": 2200}.get(account["platform"])
            if limit and len(headline) + len(content) + 2 > limit:
                raise ValueError(f"標題、空行與正文合計不可超過 {limit} 字。")
            if picture:
                image = form.get("_image")
                if (not isinstance(image, Path) or image.parent != self.app.direct.root
                        or image.suffix not in (".jpg", ".jpeg") or image.is_symlink() or not image.is_file()):
                    raise ValueError("請選擇要發布的本機 JPEG 圖片。")
                payload["image_path"] = image
            self._store_content(tid, record["version"], headline, content, request_id,
                                host=browser_destination(account["platform"]), account=account, public_tag=tag)
            self.inflight.add(request_id)
            return account, payload
        if account:
            payload.update(account_id=account["id"], external_id=account["external_id"], identity=account["identity"])
        if channel["callback_base"]:
            secret = secrets.token_urlsafe(32)
            payload.update(callback_url=channel["callback_base"] + "/publish/callback", callback_token=secret)
        self._store_content(tid, record["version"], headline, content, request_id,
                            secret, urlsplit(channel["endpoint"]).netloc, account)
        self.inflight.add(request_id)
        return channel, payload

    def submit(self, form: dict) -> bool:
        """各 HTTP 請求由獨立執行緒處理，等待 Webhook 時不佔用工作台的鎖。"""
        with self.app.lock:
            self.app.refresh_config()
            ctx = self.context(form)
            if not ctx:
                return False
            prepared = self._prepare(*ctx, form)
        if prepared:
            channel, payload = prepared
            rid = payload["request_id"]
            if channel.get("mode") in ("api", "browser"):
                worker = self._api if channel["mode"] != "browser" else self._browser
                try:
                    Thread(target=worker, args=(channel, payload), daemon=True).start()
                    form.pop("_video", None)  # 素材改由背景工作負責清除
                    form.pop("_image", None)
                except RuntimeError:
                    with self.app.lock:
                        self.inflight.discard(rid)
                        self._finish(rid, "failed", "", "無法啟動發布工作，請重新嘗試。")
                return True
            try:
                result = deliver(channel["endpoint"], channel["token"], payload)
                with self.app.lock:
                    self._finish(rid, *result)
            finally:
                with self.app.lock:
                    self.inflight.discard(rid)
        return True

    def _api(self, account, payload):
        rid = payload["request_id"]
        state, url, message = "pending", "", "尚未取得平台的發文結果，請勿重複送出。"
        try:
            result, link, note = self.app.direct.publish(account, payload)
            if result == "published" or (result == "uploaded" and account["platform"] == "youtube"
                                          and payload.get("video_privacy") in ("private", "unlisted")):
                verified = public_url(account["platform"], link)
                if verified:
                    state, url, message = result, verified, note
            elif result in ("failed", "pending"):
                state, message = result, note
        except Exception:
            # 避免把平台回應、授權憑證或包含憑證的請求網址寫入記錄。
            pass
        finally:
            if "video_path" in payload:
                try:
                    payload["video_path"].unlink(missing_ok=True)
                except OSError:
                    message += " 請檢查暫存影片清理權限。"
            with self.app.lock:
                self.inflight.discard(rid)
                if state == "failed" and message == direct.AUTH_ERROR:
                    with self.conn:
                        self.conn.execute("UPDATE media_accounts SET state='failed',message=?,version=version+1 "
                                          "WHERE id=? AND version=?", (message, account["id"], account["version"]))
                self._finish(rid, state, url, message)

    def _browser(self, account, payload):
        rid = payload["request_id"]

        def progress(message):
            with self.app.lock, self.conn:
                if not isinstance(message, str):
                    return
                self.conn.execute("UPDATE task_publications SET message=?,version=version+1 "
                                  "WHERE request_id=? AND state='pending'", (message, rid))

        state, url, message = "pending", "", media_browser.UNCONFIRMED
        reauth = False
        try:
            result = media_browser.run(self.app.accounts.root, account, payload, progress)
            verified = browser_receipt(account["platform"], result.get("url", ""), account["identity"])
            if (result.get("state") == "published" and verified and not account.get("manual")
                    and payload["operation"] == "create" and account["platform"] in direct.BROWSER_AUTO):
                state, url, message = "published", verified, result.get("message") or "已確認公開文章。"
            elif result.get("state") == "failed":
                state, message = "failed", result.get("message") or "未送出，請先檢查登入狀態。"
                reauth = result.get("reauth") is True
            elif result.get("state") == "pending":
                message = result.get("message") or message
        except media_browser.NotStarted:
            state, message = "failed", "未啟動發布。請檢查本機 Chrome、Node.js 與帳號目錄後重試。"
        except (OSError, ValueError, RuntimeError, TypeError):
            # 無法確認平台是否已受理，保留原請求，禁止自動重送。
            pass
        finally:
            if "image_path" in payload:
                try:
                    payload["image_path"].unlink(missing_ok=True)
                except OSError:
                    message += " 請檢查暫存圖片清理權限。"
            with self.app.lock:
                self.inflight.discard(rid)
                if reauth:
                    with self.conn:
                        self.conn.execute("UPDATE media_accounts SET state='failed',message=?,version=version+1 "
                                          "WHERE id=? AND version=?", (message, account["id"], account["version"]))
                self._finish(rid, state, url, message)

    def callback(self, body: dict, auth: str) -> int:
        """每次發布都有個別的回調憑證。相同結果可以重送，舊請求不能更改新版本。"""
        rid = body.get("request_id")
        if not isinstance(rid, str) or not auth.startswith("Bearer ") or not auth[7:]:
            return 403
        with self.app.lock:
            row = self.conn.execute("SELECT * FROM task_publications WHERE request_id=?", (rid,)).fetchone()
            if not row or not row["callback_hash"] or not hmac.compare_digest(_digest(auth[7:]), row["callback_hash"]):
                return 403
            state = body.get("status")
            url = body.get("published_url") or body.get("url") or ""
            if state == "published" and valid_result_url(url) and body.get("success", True) is True:
                task = self.planner.get(row["task_id"])
                channel = get_channel(self.app.cfg, task["client_id"])
                if (url in (channel["endpoint"], channel["callback_base"] + "/publish/callback")
                        or auth[7:] in url or (len(channel["token"]) >= 8 and channel["token"] in url)):
                    return 400
                message = "發布系統已回傳上線網址。"
            elif state == "failed":
                url, message = "", "發布系統回報失敗，請檢查內容與設定。"
            else:
                return 400
            if row["state"] != "pending":
                return 200 if (row["state"], row["result_url"]) == (state, url) else 409
            self._finish(rid, state, url, message)
            return 200

    def _finish(self, request_id, state, url, message):
        # 若快速回呼與同步回執矛盾，已取得的成功網址優先，避免重發。
        success_in_flight = state == "published" and request_id in self.inflight
        with self.conn:
            cur = self.conn.execute(
                "UPDATE task_publications SET version=version+1,state=?,result_url=?,message=?,updated_at=? "
                "WHERE request_id=? AND (state='pending' OR (state='failed' AND ?))",
                (state, url, message, _now(), request_id, success_in_flight))
            if not cur.rowcount or state != "published":
                return
            tid = self.conn.execute("SELECT task_id FROM task_publications WHERE request_id=?", (request_id,)).fetchone()[0]
        # 先把成功回執落盤，避免本機追蹤更新失敗導致重新發文。
        self._sync(tid)

    def _sync(self, tid: int):
        record = publication(self.planner, tid)
        try:
            self.app.refresh_config()
            task = self.planner.get(tid)
            client = self.app.cfg.find(task["client_id"])
            if not client:
                return
            ranks = self.planner.analyze(client)["ranks"]
            self.planner.update(tid, client, {"status": "live", "url": record["result_url"]}, ranks)
        except (ConfigChangedError, OSError, ValueError, sqlite3.Error):
            return
        with self.conn:
            self.conn.execute("UPDATE task_publications SET synced=1, version=version+1 WHERE task_id=?", (tid,))
            self.conn.execute(
                "INSERT INTO case_events (case_id,at,kind,text) SELECT case_id,?,'task',? FROM case_tasks WHERE task_id=?",
                (_now(), f"壓制任務 #{tid} 已發布：{record['result_url']}", tid))

