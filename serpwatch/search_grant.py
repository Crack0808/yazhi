"""SerpAPI 查詢共用授權。僅保存使用者驗證過的金鑰，不保留帳號回覆。"""
import os
import re
import secrets

from .config import load_env
from .direct import GrantStore
from .direct_http import request


_NAME = "search-serpapi"
_ACCOUNT = "https://serpapi.com/account.json"
_INVALID = "請填寫有效的 SerpAPI 金鑰，請勿輸入空白、網址或帳號密碼。"
_FAILED = "無法驗證 SerpAPI 帳戶，請核對金鑰及網路後再試。"
_READ = "無法讀取本機 SerpAPI 授權，請重新設定或移除。"


def _validate(value: str) -> None:
    if isinstance(value, str) and value.lstrip().lower().startswith("tvly-"):
        raise ValueError("這是 Tavily 金鑰，請改用 SerpAPI 的金鑰。")
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~-]{16,256}", value):
        raise ValueError(_INVALID)


def stored(cfg) -> bool:
    """即使已存的資料損壞，仍可從介面移除。"""
    root = GrantStore(cfg).root
    path = root / (_NAME + ".json")
    return not root.is_symlink() and (path.is_symlink() or path.is_file())


def key(cfg) -> str:
    store = GrantStore(cfg)
    path = store.root / (_NAME + ".json")
    try:
        if store.root.is_symlink() or path.is_symlink():
            raise ValueError
        if path.exists():
            value = store._read(_NAME).get("api_key")
            _validate(value)
            return value
    except (OSError, ValueError):
        # 已設定的帳戶損壞時，不改用另一帳戶的額度。
        raise ValueError(_READ) from None
    load_env()
    return os.environ.get("SERPAPI_KEY", "").strip()


def verify(value: str) -> None:
    """只查帳戶，不提交搜尋。請求錯誤可能包含金鑰，不轉送原始錯誤。"""
    _validate(value)
    try:
        data, _ = request("GET", _ACCOUNT, params={"api_key": value}, timeout=15)
    except Exception:
        raise ValueError(_FAILED) from None
    if (not isinstance(data, dict) or "error" in data or "errors" in data
            or not isinstance(data.get("account_id"), str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", data["account_id"])):
        raise ValueError(_FAILED)
    if "api_key" in data:
        returned = data["api_key"]
        if not isinstance(returned, str) or not returned.isascii() or not secrets.compare_digest(returned, value):
            raise ValueError(_FAILED)


def save(cfg, value: str) -> None:
    """呼叫端先在鎖外完成 verify，再在鎖內寫入同一把金鑰。"""
    _validate(value)
    try:
        GrantStore(cfg)._save(_NAME, {"api_key": value})
    except (OSError, ValueError):
        raise ValueError("無法儲存 SerpAPI 授權，請檢查本機私人目錄。") from None


def remove(cfg) -> None:
    """僅移除本機檔案，保留 .env 和程序的環境變數。"""
    root = GrantStore(cfg).root
    try:
        if root.is_symlink():
            raise ValueError
        (root / (_NAME + ".json")).unlink(missing_ok=True)
    except (OSError, ValueError):
        raise ValueError("無法移除 SerpAPI 授權，請檢查本機私人目錄。") from None
