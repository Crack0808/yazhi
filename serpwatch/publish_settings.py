"""按客戶分開儲存發布端點與憑證。頁面只使用版本、主機和是否有權杖。"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from .config import Config, ConfigChangedError
from .publish_transport import valid_endpoint

_write_lock = Lock()
_fields = ("endpoint", "token", "callback_base")
_changed = "發布設定已變更，請重新整理後再試。"


def _path(cfg: Config, client_id: str) -> Path:
    if not client_id or not cfg.find(client_id):
        raise ValueError("找不到此客戶。")
    return cfg.resolve(cfg.settings["db"]).parent / "publish-settings.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not all(isinstance(row, dict) for row in data.values()):
            raise ValueError
        return data
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError):
        raise ValueError("發布設定檔格式有誤，請檢查檔案。") from None


def _channel(data: dict, client_id: str) -> dict:
    entry = data.get(client_id, {})
    result = {key: entry.get(key, "") for key in _fields}
    if not all(isinstance(value, str) for value in result.values()):
        raise ValueError("客戶的發布設定格式有誤，請檢查檔案。")
    raw = json.dumps([client_id, result], sort_keys=True)
    result["rev"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return result


def get_channel(cfg: Config, client_id: str) -> dict:
    channel = _channel(_read(_path(cfg, client_id)), client_id)
    # 手動修改過的檔案同樣需經驗證，避免顯示網址中的帳密或送出錯誤的回呼地址。
    if any(channel[key] for key in _fields):
        channel.update(_settings(channel, channel))
    return channel


def optional_channel(cfg: Config, client_id: str) -> dict:
    """未使用 Webhook 的帳號即使設定檔損壞也能處理本機稿件。"""
    try:
        return get_channel(cfg, client_id)
    except (OSError, ValueError):
        return dict(endpoint="", token="", callback_base="", rev="")


def has_channel(cfg: Config, client_id: str) -> bool:
    path = cfg.resolve(cfg.settings["db"]).parent / "publish-settings.json"
    return any(cid.casefold() == client_id.casefold() for cid in _read(path))


def _origin(url: str) -> tuple:
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def _callback(value: str) -> str:
    if not value:
        return ""
    if valid_endpoint(value) and "?" not in value:
        parsed = urlsplit(value)
        if parsed.path in ("", "/") and (parsed.scheme == "https" or (
                parsed.hostname in ("localhost", "127.0.0.1") and parsed.port)):
            return value.removesuffix("/")
    raise ValueError("回呼基底網址只接受 HTTPS 來源或本機 HTTP 位址加連接埠，請勿包含路徑或查詢參數。")


def _settings(form: dict, old: dict) -> dict:
    if any(not isinstance(form.get(field, ""), str) for field in _fields):
        raise ValueError("請檢查發布設定的格式。")
    endpoint = form.get("endpoint", "").strip(" ") or old["endpoint"]
    if not valid_endpoint(endpoint):
        raise ValueError("請填寫有效的 HTTPS Webhook 網址。本機服務也可使用 HTTP。")
    token = form.get("token", "")
    clear = form.get("clear_token") == "1"
    if token and clear:
        raise ValueError("請選擇更新或清除權杖。")
    if not token and not clear and old["token"]:
        if not valid_endpoint(old["endpoint"]) or _origin(old["endpoint"]) != _origin(endpoint):
            raise ValueError("發布主機、協定或連接埠已變更，請重新填寫或清除舊權杖。")
        token = old["token"]
    if token and not re.fullmatch(r"[\x21-\x7e]+", token):
        raise ValueError("權杖只接受可列印的半形英數與符號，不得包含空白或換行。")
    return {"endpoint": endpoint, "token": token, "callback_base": _callback(form.get("callback_base", "").strip(" "))}


def save_channel(cfg: Config, client_id: str, form: dict) -> None:
    """只更動目標客戶的設定。在同一目錄以私有暫存檔原子替換。"""
    path = _path(cfg, client_id)
    if form.get("client", client_id) != client_id:
        raise ValueError("發布設定與客戶不符。")
    with _write_lock:
        data = _read(path)
        old = _channel(data, client_id)
        if form.get("rev") != old["rev"]:
            raise ConfigChangedError(_changed)
        updated = data.copy()
        if form.get("action") == "disconnect":
            updated.pop(client_id, None)
        else:
            updated[client_id] = _settings(form, old)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            temp = Path(directory) / path.name
            temp.touch(mode=0o600)
            temp.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if _read(path) != data or cfg.changed_on_disk():
                raise ConfigChangedError(_changed)
            temp.replace(path)
