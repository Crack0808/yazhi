"""Tavily 服務探索的共用授權。驗證時只查詢用量，不保存帳戶回覆。"""
import math
import os
import re

from .config import load_env
from .direct import GrantStore
from .direct_http import APIError, request


_NAME = "search-tavily"
_USAGE = "https://api.tavily.com/usage"
_FAILED = "無法驗證 Tavily 金鑰，請檢查網路與金鑰後再試。"


def validate(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"tvly-[A-Za-z0-9._~-]{11,251}", value):
        raise ValueError("請使用以 tvly- 開頭的 Tavily 金鑰。")


def stored(cfg) -> bool:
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
            if not path.is_file():
                raise ValueError
            value = store._read(_NAME).get("api_key")
            validate(value)
            return value
    except (OSError, ValueError):
        # 避免本機授權損壞時改扣另一個帳戶的額度。
        raise ValueError("無法讀取本機 Tavily 授權，請重新設定或移除。") from None
    try:
        load_env()
    except (OSError, ValueError):
        raise ValueError("無法讀取 Tavily 環境設定，請檢查 .env 檔案。") from None
    value = os.environ.get("TAVILY_API_KEY", "").strip()
    if value:
        validate(value)
    return value


def verify(value: str) -> None:
    """僅使用固定的用量介面，金鑰只放在 Authorization 標頭中。"""
    validate(value)
    try:
        data, _ = request("GET", _USAGE, token=value, timeout=15)
    except APIError as exc:
        if exc.status == 401:
            raise ValueError("Tavily 拒絕了這把金鑰，請確認金鑰仍有效。") from None
        if exc.status == 429:
            raise ValueError("Tavily 暫時限制請求次數，請稍後再試。") from None
        raise ValueError(_FAILED) from None
    except Exception:
        raise ValueError(_FAILED) from None
    if (not isinstance(data, dict) or any(k in data for k in ("error", "errors", "detail"))
            or not isinstance(data.get("key"), dict)):
        raise ValueError(_FAILED)
    usage = data["key"].get("usage")
    if type(usage) not in (int, float) or usage < 0 or (isinstance(usage, float) and not math.isfinite(usage)):
        raise ValueError(_FAILED)


def save(cfg, value: str) -> None:
    """呼叫端先在鎖外完成 verify，再在鎖內寫入同一把金鑰。"""
    validate(value)
    try:
        GrantStore(cfg)._save(_NAME, {"api_key": value})
    except (OSError, ValueError):
        raise ValueError("無法儲存 Tavily 授權，請檢查本機私人目錄。") from None


def remove(cfg) -> None:
    """只移除 Tavily 的本機授權，保留環境變數與其他服務的金鑰。"""
    root = GrantStore(cfg).root
    try:
        if root.is_symlink():
            raise ValueError
        (root / (_NAME + ".json")).unlink(missing_ok=True)
    except (OSError, ValueError):
        raise ValueError("無法移除 Tavily 授權，請檢查本機私人目錄。") from None
