"""透過已授權的官方 API 建立公開文字貼文或 Gist，不更新舊內容。"""
from __future__ import annotations

import re
from urllib.parse import quote, unquote

from .direct_http import APIError, request
from .direct import AUTH_ERROR as _REAUTH


_X = "https://api.x.com/2"
_GITHUB = "https://api.github.com"
_LINKEDIN = "https://api.linkedin.com"
_GH_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
_LI_HEADERS = {"LinkedIn-Version": "202611", "X-Restli-Protocol-Version": "2.0.0"}
_PENDING = ("pending", "", "尚未收到可核對的公開網址。請先到原平台確認發佈紀錄，勿重複發送。")


def _id(value):
    return str(value) if isinstance(value, (str, int)) and re.fullmatch(r"[1-9][0-9]{0,24}", str(value)) else ""


def _read(url, token, **kwargs):
    try:
        data, headers = request("GET", url, token=token, **kwargs)
    except APIError as exc:
        if exc.status in (401, 403):
            raise ValueError(_REAUTH) from None
        raise ValueError("暫時無法核對平台帳號，請確認連線及 API 額度。") from None
    except (OSError, TypeError, ValueError):
        raise ValueError(_REAUTH) from None
    if not isinstance(data, dict) or data.get("errors") or data.get("error") or not isinstance(headers, dict):
        raise ValueError(_REAUTH)
    return data, headers


def _organization(token, subject, target):
    # LinkedIn 以這位成員對此組織的有效操作權限為準，不猜測管理員角色。
    member = "urn:li:person:" + subject
    organization = "urn:li:organization:" + target
    key = (f"(impersonator:{quote(member, safe='')},organization:{quote(organization, safe='')},"
           "action:(organizationContentAuthorizationAction:(actionType:ORGANIC_SHARE_CREATE)))")
    data, _ = _read(_LINKEDIN + "/rest/organizationAuthorizations/" + key, token, headers=_LI_HEADERS)
    status, action = data.get("status"), data.get("action")
    if (data.get("organization") != organization or data.get("impersonator") != member
            or not isinstance(status, dict) or set(status) != {"com.linkedin.organization.Approved"}
            or not isinstance(action, dict) or len(action) != 1
            or not any(isinstance(a, dict) and a.get("actionType") == "ORGANIC_SHARE_CREATE"
                       for a in action.values())):
        raise ValueError("無法確認此帳號有權在指定的 LinkedIn 公司頁發文，請檢查組織 ID 與授權。")


def identify(platform: str, token: str, target: str = "") -> dict:
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,8192}", token):
        raise ValueError(_REAUTH)
    if target != "" and (platform != "linkedin" or not isinstance(target, str) or not _id(target)):
        raise ValueError("只有 LinkedIn 公司頁可指定發佈目標，請填寫數字組織 ID。")
    if platform == "x":
        result, _ = _read(_X + "/users/me", token, params={"user.fields": "protected"})
        user = result.get("data")
        if not isinstance(user, dict) or not _id(user.get("id")):
            raise ValueError(_REAUTH)
        if user.get("protected") is not False:
            raise ValueError("請使用公開的 X 帳號，並授權讀取帳號公開狀態。")
        name = user.get("username")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", name):
            raise ValueError(_REAUTH)
        subject, identity = _id(user["id"]), "@" + name
    elif platform == "github":
        user, headers = _read(_GITHUB + "/user", token, headers=_GH_HEADERS)
        scopes = headers.get("x-oauth-scopes")
        if not isinstance(scopes, str) or "gist" not in (s.strip() for s in scopes.split(",")):
            raise ValueError("請重新授權 GitHub，並允許建立 Gist。")
        name, subject = user.get("login"), _id(user.get("id"))
        if not subject or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", name):
            raise ValueError(_REAUTH)
        identity = "GitHub · " + name
    elif platform == "linkedin":
        user, _ = _read(_LINKEDIN + "/v2/userinfo", token)
        name, subject = user.get("name"), user.get("sub")
        if (not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", subject)
                or not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 120):
            raise ValueError(_REAUTH)
        if target:
            _organization(token, subject, target)
        identity = name.strip() + (" · 公司頁 " + target if target else "")
    else:
        raise ValueError("此平台不支援直接發佈文字。")
    if len(token) >= 8 and (token in identity or token in subject):
        raise ValueError(_REAUTH)
    return {"subject": subject, "identity": identity, "target": target}


def _post(platform, account, title, content):
    if platform == "github":
        return _GITHUB + "/gists", _GH_HEADERS, {
            "description": title, "public": True, "files": {"README.md": {"content": content}},
        }
    text = title + "\n\n" + content
    if platform == "x":
        return _X + "/tweets", {}, {"text": text}
    target = account["target"]
    author = "urn:li:organization:" + target if target else "urn:li:person:" + account["subject"]
    # LinkedIn 的 little 格式保留這些符號。將使用者輸入視為純文字，避免誤標記他人。
    commentary = re.sub(r"[|{}@\[\]()<>#\\*_~]", lambda m: "\\" + m.group(), text)
    return _LINKEDIN + "/rest/posts", _LI_HEADERS, {
        "author": author, "commentary": commentary, "visibility": "PUBLIC", "lifecycleState": "PUBLISHED",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
        "isReshareDisabledByAuthor": False,
    }


def _receipt(platform, account, data, headers):
    if not isinstance(data, dict) or not isinstance(headers, dict) or data.get("errors") or data.get("error"):
        return ""
    if platform == "x":
        post = data.get("data")
        if isinstance(post, dict) and _id(post.get("id")):
            return "https://x.com/" + account["identity"][1:] + "/status/" + _id(post["id"])
    elif platform == "linkedin":
        raw = headers.get("x-restli-id")
        urn = unquote(raw) if isinstance(raw, str) else ""
        if re.fullmatch(r"urn:li:(?:share|ugcPost):[1-9][0-9]{0,24}", urn):
            return "https://www.linkedin.com/feed/update/" + urn + "/"
    elif platform == "github":
        owner, gid, url = data.get("owner"), data.get("id"), data.get("html_url")
        name = account["identity"].removeprefix("GitHub · ")
        if (data.get("public") is True and isinstance(owner, dict) and _id(owner.get("id")) == account["subject"]
                and owner.get("login") == name and isinstance(gid, str) and re.fullmatch(r"[a-f0-9]{20,40}", gid)
                and url == f"https://gist.github.com/{name}/{gid}"):
            return url
    return ""


def publish(platform: str, grant: dict, payload: dict) -> tuple[str, str, str]:
    """只有明確拒絕才可重新送出。逾時、5xx 或無法解讀的成功回覆一律待確認。"""
    if payload.get("operation") != "create" or payload.get("target_url"):
        return "failed", "", "此平台僅支援建立新的公開內容。"
    if payload.get("media_url"):
        return "failed", "", "此平台目前僅支援純文字，請移除媒體附件再發佈。"
    title, content = payload.get("title"), payload.get("content")
    if any(not isinstance(s, str) or not s.strip() or re.search(r"[\x00\ud800-\udfff]", s) for s in (title, content)):
        return "failed", "", "請填寫有效的標題與內文。"
    token = grant.get("token")
    try:
        account = identify(platform, token, grant.get("target", ""))
    except ValueError as exc:
        return "failed", "", str(exc)
    if account["subject"] != grant.get("subject") or account["target"] != grant.get("target", ""):
        return "failed", "", _REAUTH
    url, headers, body = _post(platform, account, title, content)
    try:
        data, response_headers = request("POST", url, token=token, headers=headers, json_body=body)
        result = _receipt(platform, account, data, response_headers)
    except APIError as exc:
        if exc.status in (401, 403):
            return "failed", "", "平台拒絕發佈，請檢查授權、帳號權限及內容限制。"
        if exc.status in (402, 429):
            return "failed", "", "平台額度或次數不足，請先檢查 API 方案與使用限制。"
        if exc.status in (400, 404, 413, 415, 422):
            return "failed", "", "平台拒絕本次發佈，請檢查發佈目標、文字長度及內容格式。"
        return _PENDING
    except (OSError, TypeError, ValueError):
        return _PENDING
    if not result or (len(token) >= 8 and token in result):
        return _PENDING
    return "published", result, "平台已回傳公開內容網址。"
