"""建立或核對 Cloudflare 完整託管區域，新增根網域 A 並保留預設 DMARC，不覆寫既有 DNS。"""
import ipaddress
import re

from .direct_http import APIError, request
from .domain_scan import normalize_domain


_ZONES = "https://api.cloudflare.com/client/v4/zones"
_ACCOUNTS = "https://api.cloudflare.com/client/v4/accounts/"
DEFAULT_DMARC = "v=DMARC1; p=quarantine; adkim=r; aspf=r; rua=mailto:dmarc_rua@onsecureserver.net;"
_BAD_IP = "請輸入主機的公用 IPv4 位址。"
_ACCESS = "請確認 Cloudflare API 權杖具備目標區域的讀取權限及 DNS 編輯權限。"
_ACCOUNT_ACCESS = "無法核對 Cloudflare 帳戶，請確認帳戶 ID 與權杖範圍。若無可見區域，請授予帳戶設定讀取權限。"
_ZONE_ACCESS = "無法建立 Cloudflare 區域，請確認權杖的區域及 DNS 編輯權限涵蓋指定帳戶的所有區域。"
_ZONE_UNCERTAIN = "無法確認 Cloudflare 區域是否已建立，請先在指定帳戶核對。"
_NS_ERROR = "無法核對 Cloudflare 指派的名稱伺服器，已停止自動切換。"
_NOT_EMPTY = "待啟用區域含有其他 DNS 紀錄，已停止自動切換。請至 Cloudflare 核對整個區域。"
_INCOMPLETE = "Cloudflare 回覆不完整或資料不符，已停止操作，請先核對區域及 DNS 紀錄。"
_UNCERTAIN = "無法確認 DNS 紀錄是否已新增，請先至 Cloudflare 核對。"
_CONFLICT = "根網域已有衝突的 DNS 紀錄或已開啟代理，請在 Cloudflare 核對。既有紀錄未變更。"
_OTHER_TYPES = {"CAA", "CERT", "DNSKEY", "DS", "HTTPS", "LOC", "MX", "NAPTR", "OPENPGPKEY",
                "PTR", "SMIMEA", "SRV", "SSHFP", "SVCB", "TLSA", "TXT", "URI"}


class Initializing(ValueError):
    """區域仍在初始化，只可等待及重新讀取。"""


class ReadUnavailable(ValueError):
    """暫時無法查詢，稍後只讀複查。"""


def validate_ip(ip: str) -> str:
    """僅接受標準十進位的公用 IPv4 單播位址。"""
    if not isinstance(ip, str):
        raise ValueError(_BAD_IP)
    try:
        address = ipaddress.IPv4Address(ip.strip())
    except ValueError:
        raise ValueError(_BAD_IP) from None
    # Python 3.9 的 is_global 還包含部分協定保留及舊版中繼位址。
    if (str(address) != ip.strip() or not address.is_global or address.is_multicast or address.is_reserved
            or ip.strip().startswith(("192.0.0.", "192.88.99."))):
        raise ValueError(_BAD_IP)
    return str(address)


def _call(method: str, url: str, token: str, **kwargs) -> dict:
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9._~+/-]{1,4096}={0,2}", token):
        raise ValueError("請填寫有效的 Cloudflare API 權杖。")
    uncertain = _ZONE_UNCERTAIN if url == _ZONES else _UNCERTAIN
    try:
        data, _ = request(method, url, token=token, timeout=15, **kwargs)
    except (APIError, OSError, ValueError, TypeError) as exc:
        if isinstance(exc, APIError) and url.startswith(_ACCOUNTS) and exc.status in (401, 403, 404):
            raise ValueError(_ACCOUNT_ACCESS) from None
        if isinstance(exc, APIError) and exc.status in (401, 403):
            if method == "POST" and url == _ZONES:
                raise ValueError(_ZONE_ACCESS) from None
            raise ValueError(_ACCESS) from None
        if method == "GET" and (isinstance(exc, OSError) or isinstance(exc, APIError)
                                and (exc.status in (0, 408, 429) or exc.status >= 500)):
            raise ReadUnavailable("Cloudflare 暫時無法查詢或已限制請求次數，請稍後再試。") from None
        if isinstance(exc, APIError) and exc.status == 429:
            raise ValueError("Cloudflare 已限制請求次數，請稍後再試。") from None
        raise ValueError(uncertain if method == "POST" else "無法讀取 Cloudflare 資料，請檢查連線與權限。") from None
    if not isinstance(data, dict) or data.get("success") is not True or data.get("errors") != []:
        raise ValueError(uncertain if method == "POST" else _INCOMPLETE)
    return data


def _list(url: str, token: str, *, first_only=False, **params) -> list:
    """驗證權杖只需讀取第一頁。涉及新增紀錄的判斷必須能核對全部符合的結果。"""
    data = _call("GET", url, token, params={"page": 1, **params})
    rows, info = data.get("result"), data.get("result_info")
    fields = ("page", "per_page", "count", "total_count", "total_pages")
    if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
            or not isinstance(info, dict) or any(type(info.get(field)) is not int for field in fields)
            or info.get("cursor") or info.get("prev_cursor")):
        raise ValueError(_INCOMPLETE)
    size, total, pages = info["per_page"], info["total_count"], info["total_pages"]
    if (info["page"] != 1 or size <= 0 or info["count"] != len(rows) or len(rows) != min(total, size)
            or (total == 0 and pages not in (0, 1)) or (total > 0 and pages != (total + size - 1) // size)
            or (not first_only and total != len(rows))):
        raise ValueError(_INCOMPLETE)
    return rows


def verify(token: str) -> None:
    """確認權杖可讀取區域清單，不藉由寫入測試 DNS 編輯權限。"""
    _list(_ZONES, token, per_page=5, first_only=True)


def _valid_id(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-fA-F]{32}", value))


def _account_id(value: str) -> str:
    if not _valid_id(value):
        raise ValueError("請填寫 32 位十六進位的 Cloudflare 帳戶 ID。")
    return value.lower()


def _owner(row: dict) -> str:
    account = row.get("account")
    if not isinstance(account, dict) or not _valid_id(account.get("id")):
        raise ValueError(_INCOMPLETE)
    return account["id"].lower()


def verify_account(account: str, token: str) -> None:
    """先用可見區域證明帳戶歸屬。空清單也可能是權杖不符，須再核對帳戶。"""
    account = _account_id(account)
    rows = _list(_ZONES, token, first_only=True, per_page=5, **{"account.id": account})
    if rows:
        if not all(_valid_id(row.get("id")) and _owner(row) == account for row in rows):
            raise ValueError(_ACCOUNT_ACCESS)
        return
    result = _call("GET", _ACCOUNTS + account, token).get("result")
    if not isinstance(result, dict) or result.get("id") != account:
        raise ValueError(_ACCOUNT_ACCESS)


def _assigned_ns(values) -> list[str]:
    """只接受官方指派的兩台標準 NS 或三台 Foundation DNS，不採用舊有或自訂 NS。"""
    if (not isinstance(values, list) or len(values) not in (2, 3)
            or not all(isinstance(value, str) and value.isascii() for value in values)):
        raise ValueError(_NS_ERROR)
    names = [value.lower().removesuffix(".") for value in values]
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if len(set(names)) == 2 and len(names) == 2 and all(
            re.fullmatch(label + r"\.ns\.cloudflare\.com", name) for name in names):
        return names
    if (len(names) == 3 and {name.rsplit(".", 1)[-1] for name in names} == {"com", "net", "org"}
            and all(re.fullmatch(label + r"\.foundationdns\.(com|net|org)", name) for name in names)):
        return names
    raise ValueError(_NS_ERROR)


def _by_id(name: str, zone_id: str, token: str) -> dict:
    if not _valid_id(zone_id):
        raise ValueError("Cloudflare 區域 ID 格式不正確。")
    row = _call("GET", f"{_ZONES}/{zone_id}", token).get("result")
    if not isinstance(row, dict) or row.get("id") != zone_id or row.get("name") != name:
        raise ValueError(_INCOMPLETE)
    return row


def _status(row: dict) -> str:
    if row.get("status") == "initializing":
        raise Initializing("Cloudflare 區域仍在初始化，請稍後再查。")
    return row.get("status")


def _zone_data(row, name: str, *, account="") -> dict:
    if not isinstance(row, dict) or not _valid_id(row.get("id")) or row.get("name") != name:
        raise ValueError(_INCOMPLETE)
    owner = _owner(row)
    if account and owner != account:
        raise ValueError("此區域的 Cloudflare 帳戶與指定帳戶不符，已停止操作。")
    if _status(row) not in ("pending", "active") or row.get("type") != "full":
        raise ValueError("請確認 Cloudflare 區域為完整託管，且狀態為待啟用或已啟用。")
    if row.get("vanity_name_servers"):
        raise ValueError(_NS_ERROR)
    return {"id": row["id"], "status": row["status"], "ns": _assigned_ns(row.get("name_servers"))}


def zone(domain: str, account: str, token: str, *, create=False) -> dict:
    """精確查詢既有區域，避免在不同帳戶重複建立同名區域。"""
    name = normalize_domain(domain)
    account = _account_id(account)
    if type(create) is not bool:
        raise ValueError("請指定查詢或建立區域模式。")
    rows = _list(_ZONES, token, name=name, per_page=5)
    if len(rows) > 1:
        raise ValueError("找到多個同名 Cloudflare 區域，請先核對帳戶與區域。")
    if rows:
        return _zone_data(rows[0], name, account=account)
    if not create:
        return {}
    # 現行 API 的快速掃描需另行觸發。只建立 full 區域，不呼叫 scan 或 import。
    payload = {"name": name, "account": {"id": account}, "type": "full"}
    result = _call("POST", _ZONES, token, json_body=payload).get("result")
    return _zone_data(result, name, account=account)


def _matches(record: dict, domain: str, zone_id: str, *, record_name="") -> bool:
    return (isinstance(record, dict) and _valid_id(record.get("id"))
            and record.get("name") == (record_name or domain) and record.get("zone_id", zone_id) == zone_id
            and record.get("zone_name", domain) == domain)


def _same_a(record: dict, ip: str) -> bool:
    return (record.get("type") == "A" and record.get("content") == ip and record.get("proxied") is False
            and record.get("private_routing", False) is False)


def _create_a(name: str, ip: str, token: str, zone_id: str) -> str:
    payload = {"type": "A", "name": name, "content": ip, "proxied": False, "ttl": 1}
    created = _call("POST", f"{_ZONES}/{zone_id}/dns_records", token, json_body=payload).get("result")
    if not _matches(created, name, zone_id) or not _same_a(created, ip):
        raise ValueError(_UNCERTAIN)
    return created["id"]


def prepare(domain: str, ip: str, token: str, zone_id: str, *, dmarc="", dry_run=False) -> str:
    """待啟用區域僅可含指定 A 與原有的預設 DMARC。切換前的唯讀核對不得缺少任何預期紀錄。"""
    name = normalize_domain(domain)
    ip = validate_ip(ip)
    if type(dry_run) is not bool or dmarc not in ("", DEFAULT_DMARC):
        raise ValueError("請確認操作模式與原網域的 GoDaddy 預設 DMARC。")
    if dmarc and len("_dmarc." + name) > 253:
        raise ValueError("DMARC 紀錄名稱超出 DNS 長度限制，已停止切換。")
    row = _by_id(name, zone_id, token)
    if _zone_data(row, name)["status"] != "pending":
        raise ValueError("區域已啟用，請重新核對目前的名稱伺服器和 DNS 紀錄。")
    endpoint = f"{_ZONES}/{zone_id}/dns_records"
    txt_name = "_dmarc." + name
    quoted = f'"{dmarc}"'

    def matches_dmarc(record):
        # Cloudflare TXT 寫入須用雙引號包住單一字串，讀取時也相容未加外引號的同值。
        return (bool(dmarc) and _matches(record, name, zone_id, record_name=txt_name)
                and record.get("type") == "TXT" and record.get("content") in (dmarc, quoted)
                and record.get("proxied", False) is False)

    def inventory():
        found = {}
        for record in _list(endpoint, token, per_page=100):
            if _matches(record, name, zone_id) and _same_a(record, ip):
                kind = "A"
            elif matches_dmarc(record):
                kind = "TXT"
            else:
                raise ValueError(_NOT_EMPTY)
            if kind in found or record["id"] in found.values():
                raise ValueError(_NOT_EMPTY)
            found[kind] = record["id"]
        return found

    expected = inventory()
    if "A" in expected and (not dmarc or "TXT" in expected):
        return "exists"
    if dry_run:
        raise ValueError("Cloudflare 缺少預期的 A 或 DMARC 紀錄，已停止切換。")
    if "A" not in expected:
        expected["A"] = _create_a(name, ip, token, zone_id)
    if dmarc and "TXT" not in expected:
        payload = {"type": "TXT", "name": txt_name, "content": quoted, "ttl": 1}
        created = _call("POST", endpoint, token, json_body=payload).get("result")
        if not matches_dmarc(created):
            raise ValueError(_UNCERTAIN)
        expected["TXT"] = created["id"]
    if inventory() != expected:
        raise ValueError(_UNCERTAIN)
    return "created"


def ensure(domain: str, ip: str, token: str, *, dry_run=False, zone_id="") -> str:
    """回傳 exists、created，或預檢時的 missing。發送新增請求後不自動重送。"""
    name = normalize_domain(domain)
    ip = validate_ip(ip)
    if type(dry_run) is not bool:
        raise ValueError("請指定預檢或新增模式。")
    if zone_id != "":
        zone = _by_id(name, zone_id, token)
    else:
        zones = _list(_ZONES, token, name=name, per_page=5)
        if len(zones) != 1 or zones[0].get("name") != name:
            raise ValueError("未找到唯一相符的 Cloudflare 根網域，請檢查區域名稱及權杖範圍。")
        zone = zones[0]
    if _status(zone) != "active" or zone.get("type") != "full":
        raise ValueError("請確認此網域已由 Cloudflare 完整託管且狀態為啟用中。")
    zone_id = zone.get("id")
    if not _valid_id(zone_id):
        raise ValueError(_INCOMPLETE)
    endpoint = f"{_ZONES}/{zone_id}/dns_records"
    records = _list(endpoint, token, name=name, per_page=100)
    exists = False
    for record in records:
        kind = record.get("type")
        if not _matches(record, name, zone_id) or not isinstance(kind, str):
            raise ValueError(_INCOMPLETE)
        if _same_a(record, ip):
            exists = True
        elif kind in ("A", "AAAA", "CNAME", "NS"):
            raise ValueError(_CONFLICT)
        elif kind not in _OTHER_TYPES:
            raise ValueError(_INCOMPLETE)
    if exists:
        return "exists"
    if dry_run:
        return "missing"
    _create_a(name, ip, token, zone_id)
    return "created"
