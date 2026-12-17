"""以客戶既有的 Webhook 驗證外部帳號，授權操作留在發布系統。"""
from __future__ import annotations

import http.client
import json
import re
import uuid
from urllib.parse import quote, unquote, urlsplit

from .publish_settings import _origin
from .publish_transport import valid_endpoint

_MAX_REPLY = 16 * 1024
_TIMEOUT = 10
_INVALID = "發布系統未回傳有效的帳號驗證結果，請確認支援 account.connect。"
_BAD_URL = "授權網址無效，請使用與 Webhook 相同的協定、主機和連接埠。"


def _target(parsed) -> str:
    path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if parsed.query:
        path += "?" + quote(parsed.query, safe="/?%:@!$&'()*+,;=-._~[]")
    return path


def _ascii_uri(url: str) -> str:
    """HTTP Location 使用 ASCII，保留既有的百分號編碼與查詢參數順序。"""
    if url.isascii():
        return url
    parsed = urlsplit(url)
    host = parsed.netloc
    if not host.isascii():
        host = parsed.hostname.encode("idna").decode("ascii")
        if parsed.port:
            host += f":{parsed.port}"
    return f"{parsed.scheme}://{host}{_target(parsed)}"


def _post(endpoint: str, token: str, payload: dict) -> dict:
    parsed = urlsplit(endpoint)
    headers = {"Content-Type": "application/json; charset=utf-8", "Accept": "application/json",
               "User-Agent": "serpwatch/0.2", "Idempotency-Key": payload["request_id"]}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    connection = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    # 單次請求，不跟隨重新導向，也不把遠端的錯誤訊息帶回工作台。
    try:
        conn = connection(parsed.hostname, _origin(endpoint)[2], timeout=_TIMEOUT)
        try:
            conn.request("POST", _target(parsed), body=body, headers=headers)
            with conn.getresponse() as response:
                code = response.status
                raw = response.read(_MAX_REPLY + 1) if 200 <= code < 300 else b""
        finally:
            conn.close()
    except (OSError, ValueError, http.client.HTTPException):
        raise ValueError("無法連線至發布系統，請檢查 Webhook 網址及服務狀態。") from None
    if code in (401, 403):
        raise ValueError("發布系統拒絕驗證，請檢查此客戶的 Webhook 權杖。")
    if not 200 <= code < 300:
        raise ValueError("發布系統未接受帳號驗證請求，請檢查 Webhook 設定與服務狀態。")
    if len(raw) > _MAX_REPLY:
        raise ValueError("發布系統回傳的帳號驗證資料過大。")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ValueError(_INVALID) from None
    if not isinstance(data, dict) or data.get("success", True) is not True:
        raise ValueError(_INVALID)
    return data


def connect(channel: dict, account: dict) -> tuple[str, str]:
    """已驗證時回傳 (顯示身分, "")，需要授權時回傳 ("", 同源登入網址)。"""
    endpoint, token = channel.get("endpoint"), channel.get("token", "")
    if not valid_endpoint(endpoint):
        raise ValueError("請先設定有效的 HTTPS Webhook 網址。本機服務也可使用 HTTP。")
    if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{0,8192}", token):
        raise ValueError("請檢查此客戶的 Webhook 權杖格式。")
    fields = ("client_id", "platform", "external_id")
    account_id = account.get("id")
    if type(account_id) is not int or account_id <= 0 or any(
        not isinstance(account.get(k), str) or not account[k].strip() or
        not account[k].isprintable() or len(account[k]) > 1024 for k in fields
    ):
        raise ValueError("媒體帳號資料不完整，請檢查客戶、平台與外部帳號識別碼。")
    payload = {"event": "account.connect", "request_id": uuid.uuid4().hex, "account_id": account_id,
               **{k: account[k] for k in fields}}
    data = _post(endpoint, token, payload)
    if data.get("external_id") != payload["external_id"]:
        raise ValueError("發布系統回傳的外部帳號識別碼不符，請確認登入的帳號。")
    for key in ("request_id", "account_id", "client_id", "platform"):
        if key in data and (type(data[key]) is not type(payload[key]) or data[key] != payload[key]):
            raise ValueError("發布系統的回覆與本次帳號驗證請求不符，請重新登入。")

    identity, login = data.get("identity", ""), data.get("login_url", "")
    if data.get("status") == "connected" and login == "":
        if (not isinstance(identity, str) or not identity.strip() or len(identity) > 128
                or not identity.isprintable() or re.search(r"[<>]|://", identity)
                or (token and (token in identity or token in unquote(identity)))):
            raise ValueError("發布系統未回傳有效的帳號顯示名稱。")
        return identity.strip(), ""
    if data.get("status") == "login_required" and identity == "":
        if not valid_endpoint(login):
            raise ValueError(_BAD_URL)
        location, hook = _ascii_uri(login), _ascii_uri(endpoint)
        if (len(location) > 4096 or not valid_endpoint(location) or _origin(location) != _origin(hook)
                or location == hook or (token and any(token in s for s in (login, location, unquote(location))))):
            raise ValueError(_BAD_URL)
        return "", location
    raise ValueError(_INVALID)
