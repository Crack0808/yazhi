"""YouTube Data API v3，僅上傳到 OAuth 目前所代表的單一頻道。"""
from __future__ import annotations

import http.client
import json
import os
import re
import stat
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .direct_http import APIError, request

_API = "https://youtube.googleapis.com/youtube/v3"
_UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}
_LIMIT = 128 * 1024
_CHECK_DELAYS = (0, 3, 7, 20, 30) + (60,) * 14
_PENDING = ("pending", "", "尚未確認 YouTube 影片處理結果。請先在 YouTube 工作室核對上傳紀錄與處理進度，勿重複上傳。")
_WRONG_CHANNEL = "YouTube 頻道與綁定資料不符，請重新授權正確的頻道。"


def _single(data):
    if isinstance(data, dict) and not data.get("error") and not data.get("nextPageToken"):
        items = data.get("items")
        page = data.get("pageInfo", {})
        if (isinstance(page, dict) and page.get("totalResults", 1) == 1
                and isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict)):
            return items[0]
    return {}


def identify(platform: str, token: str, target: str = "") -> dict:
    """一般上傳無法在多個頻道之間指定目的地，因此只接受唯一的本人頻道。"""
    if platform != "youtube" or not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,8192}", token):
        raise ValueError("請先授權 YouTube 頻道。")
    try:
        data, _ = request("GET", _API + "/channels", token=token,
                          params={"part": "snippet", "mine": "true", "maxResults": 2})
    except APIError as exc:
        if exc.status in (401, 403):
            raise ValueError("無法讀取 YouTube 頻道，請確認授權權限及 API 配額。") from None
        raise ValueError("無法連線至 YouTube 核對頻道，請稍後再試。") from None
    channel = _single(data)
    cid, snippet = channel.get("id"), channel.get("snippet")
    title = snippet.get("title") if isinstance(snippet, dict) else None
    if (not isinstance(cid, str) or not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", cid)
            or not isinstance(title, str) or not title.strip() or len(title) > 160
            or not title.isprintable() or (len(token) >= 8 and (token in title or token in cid))):
        raise ValueError("無法確認唯一的 YouTube 頻道，請確認已建立頻道並重新選擇授權帳號。")
    if target and cid != target:
        raise ValueError(_WRONG_CHANNEL)
    return {"subject": cid, "target": cid, "identity": title.strip()}


def _metadata(payload):
    title, content = payload.get("title"), payload.get("content")
    if not isinstance(title, str) or not title.strip() or len(title) > 100:
        raise ValueError("請填寫 100 字以內的 YouTube 影片標題。")
    if not isinstance(content, str) or not content.strip() or len(content.encode("utf-8")) > 5000:
        raise ValueError("請填寫 YouTube 影片說明，UTF-8 長度不可超過 5,000 位元組。")
    if re.search(r"[<>\x00]", title + content):
        raise ValueError("YouTube 標題與說明不可含有半形尖括號。")
    privacy = payload.get("video_privacy", "public")
    if privacy not in ("public", "unlisted", "private"):
        raise ValueError("請選擇 YouTube 影片的公開範圍。")
    status = {"privacyStatus": privacy}
    for key, field in (("made_for_kids", "selfDeclaredMadeForKids"), ("contains_synthetic_media", "containsSyntheticMedia")):
        if key in payload:
            if type(payload[key]) is not bool:
                raise ValueError("請確認 YouTube 影片的受眾與內容設定。")
            status[field] = payload[key]
    return {"snippet": {"title": title, "description": content}, "status": status}


def _session(location):
    # 只採用官方上傳端點的原始查詢字串，不跟隨重新導向或改寫簽章。
    if (not isinstance(location, str) or not re.fullmatch(
            r"https://(?:www|youtube)\.googleapis\.com/upload/youtube/v3/videos\?[!-~]{1,8192}", location)
            or "#" in location or "\\" in location or re.search(r"%(?![a-fA-F0-9]{2})", location)):
        return None
    parsed = urlsplit(location)
    params = parse_qs(parsed.query, keep_blank_values=True)
    ids = params.get("upload_id", [])
    if (len(ids) != 1 or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", ids[0])
            or params.get("uploadType", ["resumable"]) != ["resumable"]):
        return None
    return parsed.hostname, parsed.path + "?" + parsed.query


def _put(session, token, stream, size, mime):
    # https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol
    # 指定 Content-Length，讓 http.client 從檔案分段讀取，整段影片只送一次。
    host, path = session
    conn = http.client.HTTPSConnection(host, timeout=120, blocksize=256 * 1024)
    try:
        conn.request("PUT", path, body=stream, headers={
            "Authorization": "Bearer " + token, "Content-Type": mime, "Content-Length": str(size),
        })
        with conn.getresponse() as response:
            if response.status not in (200, 201):
                return {}
            raw = response.read(_LIMIT + 1)
            if len(raw) > _LIMIT:
                return {}
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) and not data.get("error") else {}
    finally:
        conn.close()


def _verify(token, cid, receipt, privacy):
    vid = receipt.get("id")
    snippet = receipt.get("snippet", {})
    if (not isinstance(vid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) or (len(token) >= 8 and token in vid)
            or not isinstance(snippet, dict) or snippet.get("channelId", cid) != cid):
        return _PENDING
    url = "https://www.youtube.com/watch?v=" + vid
    # 前一分鐘較密集查詢，後續每分鐘一次，最長約 15 分鐘。絕不重送影片。
    deadline = time.monotonic() + sum(_CHECK_DELAYS)
    for delay in _CHECK_DELAYS:
        if delay:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(delay, remaining))
        data, _ = request("GET", _API + "/videos", token=token,
                          params={"part": "snippet,status,processingDetails", "id": vid})
        if isinstance(data, dict) and data.get("items") == [] and not data.get("error"):
            continue  # 新影片可能尚未出現在查詢結果中。
        item = _single(data)
        info, status, processing = item.get("snippet"), item.get("status"), item.get("processingDetails", {})
        if (item.get("id") != vid or not isinstance(info, dict) or info.get("channelId") != cid
                or not isinstance(status, dict) or not isinstance(processing, dict)
                or status.get("publishAt")
                or status.get("failureReason") or status.get("rejectionReason") or processing.get("processingFailureReason")):
            return _PENDING
        actual = status.get("privacyStatus")
        if actual != privacy:
            if actual == "private" and privacy == "public":
                return "pending", "", "YouTube 回報影片為私人。請至 YouTube 工作室核對公開範圍、頻道設定與平台限制，勿重複上傳。"
            return "pending", "", "影片公開範圍與要求不符或無法確認，請立即至 YouTube 工作室核對，勿重複上傳。"
        uploaded, processed = status.get("uploadStatus"), processing.get("processingStatus")
        if uploaded == "processed" and processed in (None, "succeeded"):
            if privacy in ("private", "unlisted"):
                scope = "私人" if privacy == "private" else "不公開"
                return "uploaded", url, f"已上傳至 YouTube，影片設為「{scope}」，不追蹤搜尋排名。"
            return "published", url, "已確認 YouTube 影片處理完成且已公開。"
        if uploaded not in ("uploaded", "processed") or processed not in (None, "processing", "succeeded"):
            return _PENDING
    return _PENDING


def publish(platform: str, grant: dict, payload: dict) -> tuple[str, str, str]:
    """從受控的暫存檔上傳新影片。上層負責保管與移除暫存檔。"""
    if (platform != "youtube" or payload.get("platform", platform) != platform
            or payload.get("operation") != "create" or payload.get("target_url")):
        return "failed", "", "YouTube 直接發布僅支援上傳新影片。"
    token, cid = grant.get("token"), grant.get("subject")
    if not cid or cid != grant.get("target"):
        return "failed", "", _WRONG_CHANNEL
    try:
        metadata = _metadata(payload)
    except UnicodeError:
        return "failed", "", "標題或說明的文字編碼無效。"
    except ValueError as exc:
        return "failed", "", str(exc)
    started = False
    try:
        path = Path(payload.get("video_path") or "")
        mime = _TYPES.get(path.suffix.lower())
        if not mime or not path.is_absolute() or path.is_symlink() or not path.is_file():
            return "failed", "", "請選擇 MP4、MOV 或 WebM 影片。"
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            size = info.st_size
            if not stat.S_ISREG(info.st_mode) or not 0 < size <= 256 * 1024**3:
                return "failed", "", "影片檔案不能為空或超過 256 GiB。"
            try:
                identify(platform, token, cid)
            except ValueError as exc:
                return "failed", "", str(exc)
            _, headers = request("POST", _UPLOAD, token=token,
                                 params={"part": "snippet,status", "uploadType": "resumable"},
                                 json_body=metadata, headers={"X-Upload-Content-Length": str(size),
                                                             "X-Upload-Content-Type": mime})
            session = _session(headers.get("location"))
            if not session:
                return "failed", "", "無法核對 YouTube 上傳位址，未傳送影片。"
            started = True
            receipt = _put(session, token, stream, size, mime)
        return _verify(token, cid, receipt, metadata["status"]["privacyStatus"])
    except (APIError, OSError, http.client.HTTPException, TypeError, ValueError, RecursionError):
        if started:
            return _PENDING
        return "failed", "", "無法建立 YouTube 上傳作業，請確認影片、授權與 API 配額。"
