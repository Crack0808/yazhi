"""發布 Webhook 的單次傳送與回執判讀。結果不明時保留待確認，避免重複發文。"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
from urllib.parse import quote, urlsplit

_MAX_REPLY = 64 * 1024
_TIMEOUT = 15
_UNKNOWN = ("pending", "", "無法確認發布結果，請先核對發布系統的紀錄，避免重複發布。")
_ACCEPTED = ("pending", "", "發布系統已受理，等待確認上線網址。")
_FAILED = ("failed", "", "發布系統回報失敗，請檢查內容與發布設定。")


def valid_result_url(url: str) -> bool:
    """接受完整的 HTTP(S) 網址，排除隱藏的帳密和模稜兩可的主機或連接埠。"""
    if not isinstance(url, str) or re.search(r'[\s\x00-\x1f\x7f\\<>"\ud800-\udfff]|%(?![\da-fA-F]{2})', url):
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if parsed.scheme not in ("http", "https") or not host or parsed.username is not None:
            return False
        if parsed.port == 0 or not re.fullmatch(r"(?:\[[\da-fA-F:.]+\]|[^:\[\]%]+)(?::[0-9]+)?", parsed.netloc):
            return False
        if parsed.netloc.startswith("["):
            ipaddress.IPv6Address(host)
        elif re.fullmatch(r"[\d.]+", host):
            ipaddress.IPv4Address(host)
        else:
            domain = host.encode("idna").decode("ascii").removesuffix(".")
            return len(domain) <= 253 and all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in domain.split(".")
            )
    except ValueError:
        return False
    return True


def valid_endpoint(url: str) -> bool:
    if not valid_result_url(url) or "#" in url:
        return False
    parsed = urlsplit(url)
    return parsed.scheme == "https" or parsed.hostname in ("localhost", "127.0.0.1", "::1")


def _receipt(response: http.client.HTTPResponse, endpoint: str, request_id: str) -> tuple[str, str, str]:
    code = response.status
    if 400 <= code < 500 and code not in (408, 409, 425, 499):
        return "failed", "", f"發布系統拒絕請求（HTTP {code}），請檢查授權、設定與內容。"
    if code == 202:
        return _ACCEPTED
    if not 200 <= code < 300:
        return _UNKNOWN
    raw = response.read(_MAX_REPLY + 1)
    if len(raw) > _MAX_REPLY:
        return _UNKNOWN
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or data.get("request_id", request_id) != request_id:
        return _UNKNOWN
    status = data.get("status", "published")
    if isinstance(status, str):
        status = status.strip().lower()
    if data.get("success") is False or status in ("failed", "error"):
        return _FAILED
    if status in ("accepted", "queued", "pending", "processing"):
        return _ACCEPTED
    url = data.get("published_url") or data.get("url")
    if (status in ("published", "success", "live") and data.get("success", True) is True
            and valid_result_url(url) and url != endpoint):
        return "published", url, "發布成功，已取得上線網址。"
    return _UNKNOWN


def deliver(endpoint: str, token: str, payload: dict) -> tuple[str, str, str]:
    """回傳狀態、上線網址和可安全顯示的提示。不跟隨轉址，也不自動重送。"""
    if not valid_endpoint(endpoint):
        return "failed", "", "請設定有效的 HTTPS 發布網址。本機服務也可使用 HTTP。"
    key = payload.get("request_id")
    if not isinstance(key, str) or not re.fullmatch(r"[\x21-\x7e]+", key):
        return "failed", "", "缺少有效的發布請求識別碼。"
    headers = {"Content-Type": "application/json; charset=utf-8", "Accept": "application/json",
               "User-Agent": "serpwatch/0.2", "Idempotency-Key": key}
    if token:
        if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]+", token):
            return "failed", "", "發布令牌格式有誤，請檢查設定。"
        headers["Authorization"] = "Bearer " + token
    try:
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return "failed", "", "無法編碼發布內容，請檢查輸入資料。"
    parsed = urlsplit(endpoint)
    path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if parsed.query:
        path += "?" + quote(parsed.query, safe="/?%:@!$&'()*+,;=-._~[]")
    connection = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    conn = connection(parsed.hostname, port, timeout=_TIMEOUT)
    try:
        conn.request("POST", path, body=raw, headers=headers)
        with conn.getresponse() as response:
            state, url, message = _receipt(response, endpoint, key)
            if url and (url == payload.get("callback_url") or
                        any(s and len(s) >= 8 and s in url for s in (token, payload.get("callback_token")))):
                return _UNKNOWN
            return state, url, message
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        # 發送後斷線或回執無法解析，不代表遠端沒有完成。例外可能含憑證，切勿回顯。
        return _UNKNOWN
    finally:
        conn.close()
