"""只向 IANA 列出的 RDAP 服務查詢網域註冊紀錄，不連線到候選網域。"""
from __future__ import annotations

import json
import re
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

from .direct_http import APIError, request

_BOOTSTRAP = "https://data.iana.org/rdap/dns.json"
_TWNIC = ("https://ccrdap.twnic.tw/tw/", "https://ccrdap.twnic.tw/taiwan/")
_ACCEPT = "application/rdap+json, application/json"
_TIMEOUT = 8
_CACHE_TTL = 24 * 60 * 60
_cache_lock = threading.Lock()
_cache_until = 0.0
_services: dict[str, str] = {}

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_TIMESTAMP = re.compile(
    r"(\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d)(?:\.(\d+))?([Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)", re.ASCII
)
_INVALID = "請輸入有效的完整網域名稱，例如 example.com，勿包含網址、路徑或 IP 位址。"


def normalize_domain(value: str) -> str:
    """保留完整網域層級，統一轉為小寫 ASCII，移除末尾的根標籤。"""
    if not isinstance(value, str):
        raise ValueError(_INVALID)
    value = value.strip()
    if not value.isprintable() or len(value) > 1024:
        raise ValueError(_INVALID)
    try:
        name = value.encode("idna").decode("ascii").lower().removesuffix(".")
        labels = name.split(".")
        if (len(name) > 253 or len(labels) < 2 or not all(_LABEL.fullmatch(s) for s in labels)
                or not (re.fullmatch("[a-z]{2,63}", labels[-1]) or labels[-1].startswith("xn--"))):
            raise ValueError(_INVALID)
        # IDNA 編碼會原樣保留 ASCII，因此另行檢查輸入的 Punycode。
        if "xn--" in name:
            name.encode("ascii").decode("idna")
    except UnicodeError:
        raise ValueError(_INVALID) from None
    return name


def parse_domains(text: str) -> list[str]:
    """依首次出現順序去重。遇到錯誤時指出位置，避免回顯可能含帳密的輸入。"""
    if not isinstance(text, str):
        raise ValueError(_INVALID)
    names = {}
    for index, match in enumerate(re.finditer(r"[^\s,，、]+", text), 1):
        try:
            names[normalize_domain(match.group())] = None
        except ValueError:
            raise ValueError(f"第 {index} 筆格式錯誤。{_INVALID}") from None
    return list(names)


def _valid_base(url: str) -> bool:
    # 僅採用 IANA 提供的標準 HTTPS 服務網址，不接受帳密、參數、跳脫字元或非標準埠。
    if not isinstance(url, str) or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::443)?(?:/[A-Za-z0-9._/-]*)?", url):
        return False
    parts = urlsplit(url)
    try:
        host = normalize_domain(parts.hostname)
    except ValueError:
        return False
    return (host == parts.hostname and not host.endswith((".localhost", ".local", ".internal", ".home.arpa"))
            and ".." not in parts.path.split("/"))


def _service_map() -> dict[str, str]:
    global _services, _cache_until
    with _cache_lock:
        if time.monotonic() < _cache_until:
            return _services
        data, _ = request("GET", _BOOTSTRAP, timeout=_TIMEOUT)
        records = data.get("services")
        if not isinstance(records, list) or not records:
            raise ValueError
        services = {}
        for record in records:
            if (not isinstance(record, list) or len(record) != 2
                    or not all(isinstance(items, list) for items in record)):
                raise ValueError
            suffixes, urls = record
            base = next((url.rstrip("/") + "/" for url in urls if _valid_base(url)), "")
            for suffix in suffixes:
                if not isinstance(suffix, str):
                    raise ValueError
                if not services.get(suffix.lower()):
                    services[suffix.lower()] = base
        _services = services
        _cache_until = time.monotonic() + _CACHE_TTL
        return services


def _base_for(name: str) -> str:
    # RFC 9224 §4 以完整標籤為單位，採用最長的相符後綴。
    services = _service_map()
    labels = name.split(".")
    for offset in range(len(labels)):
        suffix = ".".join(labels[offset:])
        if suffix in services:
            return services[suffix]
    return ""


def _registry_record(base: str, name: str) -> dict:
    url = base + "domain/" + name
    if base not in _TWNIC or sys.platform != "darwin" or ssl.HAS_TLSv1_3:
        data, _ = request("GET", url, timeout=_TIMEOUT, headers={"Accept": _ACCEPT})
        return data
    # macOS 內建 Python 3.9 的 LibreSSL 2.8 最高只支援 TLS 1.2，與 TWNIC 握手失敗。
    # 改用系統 curl 連線到相同的 IANA 指定端點。保留憑證驗證，停用設定檔與轉址。
    try:
        response = subprocess.run(
            ["/usr/bin/curl", "--disable", "--silent", "--proto", "=https", "--max-redirs", "0",
             "--max-time", str(_TIMEOUT), "--max-filesize", "1048576", "--user-agent", "SerpWatch/1.0",
             "--header", "Accept: " + _ACCEPT, "--write-out", "\n%{http_code}", "--url", url],
            env={}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=_TIMEOUT + 1,
        )
        raw, separator, code = response.stdout.rpartition(b"\n")
        if not separator or len(raw) > 1048576 or not re.fullmatch(rb"[0-9]{3}", code):
            raise APIError()
        if code != b"200":
            raise APIError(int(code))
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise APIError()
        return data
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        raise APIError() from None


def _expiration(events: list) -> Optional[datetime]:
    """只採用註冊局的 expiration，避免把註冊商或聯絡人的日期視為網域到期日。"""
    dates = []
    for event in events:
        if not isinstance(event, dict) or event.get("eventAction") != "expiration":
            continue
        value = event.get("eventDate")
        match = _TIMESTAMP.fullmatch(value) if isinstance(value, str) else None
        if not match:
            continue
        # RFC 3339 允許任意位數的小數秒。Python 3.9 只接受三位或六位。
        when, decimal, offset = match.groups()
        fraction = (decimal or "")[:6].ljust(6, "0")
        if offset in ("Z", "z"):
            offset = "+00:00"
        try:
            stamp = datetime.fromisoformat(f"{when}.{fraction}{offset}")
            dates.append(stamp.astimezone(timezone.utc))
        except (ValueError, OverflowError):
            continue
    return max(dates, default=None)


def _result(status: str, detail: str, expires_at: str = "") -> dict:
    return {"status": status, "expires_at": expires_at, "detail": detail}


def _registration(name: str, data: dict) -> dict:
    statuses = data.get("status", [])
    events = data.get("events", [])
    if ("errorCode" in data or data.get("objectClassName") != "domain"
            or normalize_domain(data.get("ldhName") or data.get("unicodeName")) != name
            or not isinstance(statuses, list) or not all(isinstance(s, str) for s in statuses)
            or not isinstance(events, list)):
        raise ValueError
    states = {s.lower().replace(" ", "") for s in statuses}
    expiry = _expiration(events)
    expires_at = expiry.isoformat() if expiry else ""
    # ICANN：pending delete 可與贖回或恢復狀態並列，此時後兩者優先。
    if "pendingrestore" in states:
        return _result("redemption", "網域正在辦理恢復，尚未釋出。", expires_at)
    if "redemptionperiod" in states:
        return _result("redemption", "網域仍在贖回期，原持有人可申請恢復。", expires_at)
    if "pendingdelete" in states:
        return _result("pending_delete", "網域待刪除，尚未釋出。", expires_at)
    if expiry and expiry <= datetime.now(timezone.utc):
        return _result("expired", "已過註冊局列出的到期日，仍有註冊紀錄。", expires_at)
    if not expiry:
        return _result("registered", "查有註冊紀錄，未提供有效到期日。")
    return _result("registered", "查有註冊紀錄，尚未到期。", expires_at)


def check_domain(domain: str) -> dict:
    """單次查詢，不追蹤轉址、不重試，也不將回應原文或聯絡人資料傳給介面。"""
    try:
        name = normalize_domain(domain)
    except ValueError:
        return _result("error", _INVALID)
    base = ""
    try:
        base = _base_for(name)
        if not base:
            return _result("unsupported", "IANA 未列出此網域後綴的 HTTPS RDAP 服務。")
        return _registration(name, _registry_record(base, name))
    except APIError as exc:
        if exc.status == 429:
            return _result("rate_limited", "查詢次數已達服務上限，請稍後再試。")
        if base and exc.status == 404:
            return _result("not_found", "RDAP 查無紀錄，能否註冊仍需向註冊商確認。")
        return _result("error", "無法取得 RDAP 註冊資料，請稍後再試。")
    except (ValueError, OverflowError):
        return _result("error", "RDAP 回覆格式有誤或網域不符，無法確認。")
