"""Meta 官方 API。只建立新貼文，綁定固定目標，在取得原站永久連結後才確認上線。"""
from __future__ import annotations

import ipaddress
import re
import time
from urllib.parse import parse_qs, urlsplit

from .direct_http import APIError, request
from .media_platforms import public_url
from .publish_transport import valid_result_url

_GRAPH = {
    "facebook": "https://graph.facebook.com/v26.0",
    "instagram": "https://graph.instagram.com/v26.0",
    "threads": "https://graph.threads.com/v1.0",
}
_VERIFY = "無法核對帳號及發布權限，請重新授權正確的帳號。"
_MISMATCH = "帳號或發布目標與原綁定資料不符，請重新授權。"
_PAGE = "這個帳號可管理多個 Facebook 粉絲專頁，請填入要發布的 Page ID。"
_PENDING = ("pending", "", "尚未取得可核對的公開網址，請先確認原站發布紀錄，勿重複發送。")


def _id(value):
    return str(value) if isinstance(value, (str, int)) and re.fullmatch(r"[1-9][0-9]{0,29}", str(value)) else ""


def _token(value):
    return isinstance(value, str) and re.fullmatch(r"[!-~]{1,8192}", value)


def _get(platform, path, token, **params):
    data, _ = request("GET", _GRAPH[platform] + "/" + path, token=token, params=params)
    if not isinstance(data, dict) or data.get("error") or data.get("errors"):
        raise APIError()
    return data


def _managed_page(token, target):
    permissions = _get("facebook", "me/permissions", token).get("data")
    if not isinstance(permissions, list):
        raise ValueError(_VERIFY)
    required = {"pages_show_list", "pages_manage_posts", "pages_read_engagement"}
    granted = {row.get("permission") for row in permissions if isinstance(row, dict)
               and row.get("status") == "granted" and isinstance(row.get("permission"), str)}
    if not required <= granted:
        raise ValueError("請允許讀取粉絲專頁清單、讀取互動及管理貼文，再重新授權。")
    # 不直接跟隨回傳的 next URL。只取游標，在固定 Graph 主機上查詢下一頁。
    params = {"fields": "id,name,access_token,tasks", "limit": 100}
    for _ in range(20):
        result = _get("facebook", "me/accounts", token, **params)
        rows = result.get("data")
        paging = result.get("paging", {})
        if not isinstance(rows, list) or not isinstance(paging, dict):
            raise ValueError(_VERIFY)
        if not target and (len(rows) > 1 or paging.get("next")):
            raise ValueError(_PAGE)
        matches = [row for row in rows if isinstance(row, dict) and (not target or _id(row.get("id")) == target)]
        if len(matches) > 1:
            raise ValueError(_PAGE)
        if matches:
            page = matches[0]
            tasks = page.get("tasks")
            if not isinstance(tasks, list) or not any(t in tasks for t in ("CREATE_CONTENT", "PROFILE_PLUS_CREATE_CONTENT")):
                raise ValueError("請確認你有這個 Facebook 粉絲專頁的建立內容權限。")
            if not _id(page.get("id")) or not _token(page.get("access_token")):
                raise ValueError(_VERIFY)
            return _id(page["id"]), page["access_token"]
        cursors = paging.get("cursors")
        after = cursors.get("after") if isinstance(cursors, dict) else None
        if not paging.get("next") or not isinstance(after, str) or not after or after == params.get("after"):
            break
        params["after"] = after
    raise ValueError("找不到已授權的 Facebook 粉絲專頁，請核對 Page ID 和管理權限。")


def _facebook(token, target):
    # Page Token 的 /me 指向專頁。User Token 無法讀取專頁專屬欄位，須先選定專頁。
    fields = "id,name,category,can_post,is_published"
    original = token
    try:
        page = _get("facebook", "me", token, fields=fields)
    except APIError as exc:
        error = exc.data.get("error")
        if exc.status != 400 or not isinstance(error, dict) or error.get("code") != 100:
            raise
        target, token = _managed_page(token, target)
        page = _get("facebook", "me", token, fields=fields)
    subject, name = _id(page.get("id")), page.get("name")
    if not subject or not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 160:
        raise ValueError(_VERIFY)
    if target and target != subject:
        raise ValueError(_MISMATCH)
    if not page.get("category") or page.get("can_post") is not True or page.get("is_published") is not True:
        raise ValueError("請選擇已公開且具有發文權限的 Facebook 粉絲專頁。")
    result = {"subject": subject, "identity": name.strip(), "target": subject}
    if token != original:
        result["token"] = token
    return result


def _profile(platform, token, target):
    instagram = platform == "instagram"
    fields = "user_id,username,account_type" if instagram else "id,username"
    user = _get(platform, "me", token, fields=fields)
    # Instagram Login 的 /me 亦有以 data 陣列包裝單一專業帳號的回覆。
    if instagram and "data" in user:
        rows = user["data"]
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError(_VERIFY)
        user = rows[0]
    subject = _id(user.get("user_id" if instagram else "id"))
    username = user.get("username")
    if not subject or not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username):
        raise ValueError(_VERIFY)
    if target and target != subject:
        raise ValueError(_MISMATCH)
    if instagram and str(user.get("account_type")).upper() not in ("BUSINESS", "MEDIA_CREATOR", "CREATOR"):
        raise ValueError("Instagram 發布需要商業或創作者專業帳號。")
    # 這些唯讀端點可核對發文授權與剩餘額度，無須建立測試貼文。
    edge = "content_publishing_limit" if instagram else "threads_publishing_limit"
    limits = _get(platform, subject + "/" + edge, token, fields="quota_usage,config").get("data")
    if not isinstance(limits, list) or len(limits) != 1 or not isinstance(limits[0], dict):
        raise ValueError(_VERIFY)
    usage, config = limits[0].get("quota_usage"), limits[0].get("config")
    total = config.get("quota_total") if isinstance(config, dict) else None
    if type(usage) is not int or usage < 0 or type(total) is not int or total < 0:
        raise ValueError(_VERIFY)
    if usage >= total:
        raise ValueError("此帳號目前的 API 發布額度已用完，請稍後再試。")
    return {"subject": subject, "identity": "@" + username, "target": subject}


def identify(platform: str, token: str, target: str = "") -> dict:
    if not isinstance(platform, str) or platform not in _GRAPH or not _token(token):
        raise ValueError(_VERIFY)
    if target != "" and (not isinstance(target, str) or not _id(target)):
        raise ValueError("請填寫正確的數字帳號 ID 或 Facebook Page ID。")
    try:
        result = _facebook(token, target) if platform == "facebook" else _profile(platform, token, target)
    except (APIError, OSError, TypeError, KeyError):
        raise ValueError(_VERIFY) from None
    for secret in (token, result.get("token", "")):
        if secret and (secret in (result["identity"].lstrip("@"), result["subject"]) or
                       len(secret) >= 8 and secret in result["identity"]):
            raise ValueError(_VERIFY)
    return result


def _jpeg(url):
    if not valid_result_url(url) or len(url) > 4096 or "#" in url:
        return False
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.path.lower().endswith((".jpg", ".jpeg")):
        return False
    host = parsed.hostname.rstrip(".")
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".localhost", ".internal", ".lan"))


def _text(platform, payload):
    if payload.get("operation") != "create":
        raise ValueError("此平台僅支援建立新貼文，無法自動更新原文。")
    title, content = payload.get("title"), payload.get("content")
    if not all(isinstance(s, str) and s.strip() for s in (title, content)):
        raise ValueError("請填寫標題及正文。")
    text = title + "\n\n" + content
    if platform == "threads" and len(text) > 500:
        raise ValueError("Threads 標題、空行與正文合計不可超過 500 字。")
    if platform == "instagram":
        if len(text) > 2200:
            raise ValueError("Instagram 標題、空行與正文合計不可超過 2,200 字。")
        if not _jpeg(payload.get("media_url")):
            raise ValueError("Instagram 需要一張公開 HTTPS JPEG 圖片，網址路徑須以 .jpg 或 .jpeg 結尾。")
    elif payload.get("media_url"):
        raise ValueError("此平台目前只支援文字貼文，請移除圖片網址。")
    return text


def _post(platform, path, token, form):
    data, _ = request("POST", _GRAPH[platform] + "/" + path, token=token, form=form)
    if not isinstance(data, dict) or data.get("error") or data.get("errors"):
        raise APIError()
    return data.get("id")


def _container(platform, grant, payload, text):
    instagram = platform == "instagram"
    params = ({"image_url": payload["media_url"], "caption": text} if instagram else
              {"media_type": "TEXT", "text": text})
    path = grant["target"] + ("/media" if instagram else "/threads")
    cid = _id(_post(platform, path, grant["token"], params))
    if not cid:
        raise APIError()
    field = "status_code" if instagram else "status"
    # 僅輪詢讀取，不重送建立或發布請求。Meta 建議每分鐘查詢一次。
    for attempt in range(3):
        if attempt:
            time.sleep(60)
        data = _get(platform, cid, grant["token"], fields=field)
        if "id" in data and _id(data["id"]) != cid:
            raise APIError()
        status = data.get(field)
        if status == "FINISHED":
            return cid
        if status in ("ERROR", "EXPIRED"):
            raise ValueError("平台無法處理素材，尚未發布。請檢查文字及圖片格式與來源。")
        if status != "IN_PROGRESS":
            raise APIError()
    raise ValueError("平台仍在處理素材，本次未執行發布。請稍後再試。")


def _permalink(platform, grant, post_id):
    facebook = platform == "facebook"
    if facebook:
        if not isinstance(post_id, str) or not re.fullmatch(grant["target"] + r"_[1-9][0-9]*", post_id):
            return ""
    else:
        post_id = _id(post_id)
        if not post_id:
            return ""
    fields = "id,permalink_url,is_published" if facebook else "id,username,permalink"
    data = _get(platform, post_id, grant["token"], fields=fields)
    if str(data.get("id")) != post_id:
        return ""
    if facebook:
        if data.get("is_published") is not True:
            return ""
        url = public_url(platform, data.get("permalink_url"))
        parsed = urlsplit(url)
        if parsed.path in ("/permalink.php", "/story.php"):
            query = parse_qs(parsed.query)
            if query.get("id") != [grant["target"]]:
                return ""
            slug = query["story_fbid"][0]
        elif "/posts/" in parsed.path:
            _, owner, _, slug = parsed.path.split("/")
            if owner.isdecimal() and owner != grant["target"]:
                return ""
        else:
            return ""
        # Facebook 也可能回傳不透明的 pfbid，此時依據前面核對過的貼文 ID。
        if slug.isdecimal() and slug != post_id.split("_")[1]:
            return ""
    else:
        if data.get("username") != grant["identity"][1:]:
            return ""
        url = public_url(platform, data.get("permalink"), grant["identity"])
        if platform == "instagram" and not urlsplit(url).path.startswith("/p/"):
            return ""
    return url if len(grant["token"]) < 8 or grant["token"] not in url else ""


def publish(platform: str, grant: dict, payload: dict) -> tuple[str, str, str]:
    try:
        text = _text(platform, payload)
        current = identify(platform, grant.get("token"), grant.get("target"))
        if any(current[k] != grant.get(k) for k in ("subject", "target", "identity")):
            raise ValueError(_MISMATCH)
    except ValueError as exc:
        return "failed", "", str(exc)
    # 即使傳入的是使用者令牌，也只能用已核實專頁的令牌發布。
    grant = {**grant, **current}
    try:
        if platform == "facebook":
            path, form = "/feed", {"message": text, "published": "true"}
        else:
            cid = _container(platform, grant, payload, text)
            path = "/media_publish" if platform == "instagram" else "/threads_publish"
            form = {"creation_id": cid}
        post_id = _post(platform, grant["target"] + path, grant["token"], form)
    except APIError as exc:
        error = exc.data.get("error")
        if isinstance(error, dict) and (error.get("is_transient") or error.get("code") in (1, 2)):
            return _PENDING
        if exc.status in (400, 401, 403, 404, 413, 422, 429):
            return "failed", "", "平台拒絕此請求，請確認發布權限、額度及內容格式。"
        return _PENDING
    except ValueError as exc:
        return "failed", "", str(exc)
    try:
        url = _permalink(platform, grant, post_id)
    except (APIError, OSError, ValueError, TypeError):
        return _PENDING
    return ("published", url, "已取得平台回傳的公開貼文網址。") if url else _PENDING
