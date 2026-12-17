"""GoDaddy 正式環境。PAT 用 Domains v3，舊版金鑰組用 v1，只變更名稱伺服器。"""
import http.client
import json
import re
import uuid
from datetime import datetime, timezone

from .domain_scan import normalize_domain
from .provision_dns import DEFAULT_DMARC, _assigned_ns


_HOST = "api.godaddy.com"
_V3 = "/v3/domains/domain-names"
_V1 = "/v1/domains"
_OPERATIONS = "/v3/domains/operations/"
_OP_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_PENDING = {"PENDING_DNS", "PENDING_DNS_ACTIVE", "PENDING_DNS_INACTIVE", "PENDING_UPDATE_DNS",
            "PENDING_EPP_UPDATE", "PENDING_UPDATE", "PENDING_UPDATE_API", "PENDING_UPDATE_API_RESPONSE"}
_AUTH = "請核對 GoDaddy 正式環境憑證、帳戶資格與網域讀取或名稱伺服器變更權限。"
_BAD = "無法核對 GoDaddy 的完整回覆，請稍後重試。"
_UNCERTAIN = "無法確認 GoDaddy 是否受理變更，請先核對名稱伺服器，勿重複送出。"
_IN_USE = "此網域有自訂、郵件或無法辨識的 DNS 紀錄，已停止自動切換。"
_DEFAULT = "只可自動切換使用 GoDaddy 預設名稱伺服器的新網域。"
_INACTIVE = "GoDaddy 網域已到期、受限制或正在變更，請先核對網域狀態。"
_LIMIT = 1024 * 1024
_ALLOWED_CODES = {"OK", "ADD_PERIOD", "AUTO_RENEW_PERIOD", "RENEW_PERIOD", "TRANSFER_PERIOD",
                  "CLIENT_DELETE_PROHIBITED", "SERVER_DELETE_PROHIBITED",
                  "CLIENT_TRANSFER_PROHIBITED", "SERVER_TRANSFER_PROHIBITED"}


class Rejected(ValueError):
    """GoDaddy 明確拒絕寫入。逾時、轉址或回覆不明不屬於此類。"""


class Pending(ValueError):
    """僅表示網域正在變更，不能據此判定委派完成或再次寫入。"""


class ReadUnavailable(ValueError):
    """暫時無法查詢，稍後只讀複查。"""


def _authorization(key, secret):
    if (not isinstance(key, str) or not isinstance(secret, str)
            or not re.fullmatch(r"[!-~]{1,8192}", key)):
        raise ValueError(_AUTH)
    if secret == "":
        return "Bearer " + key
    if ":" in key or not re.fullmatch(r"[!-~]{1,1024}", secret):
        raise ValueError(_AUTH)
    return "sso-key " + key + ":" + secret


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _call(key, secret, path, *, method="GET", payload=None):
    """固定主機及認證，不轉址、不重試，不保留 HTTP 錯誤內容或聯絡人資料。"""
    headers = {"Authorization": _authorization(key, secret), "Accept": "application/json",
               "User-Agent": "SerpWatch/1.0"}
    body = None
    writing = method != "GET"
    if writing:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
        if not secret:
            headers["Idempotency-Key"] = str(uuid.uuid4())
    error = _UNCERTAIN if writing else _BAD
    try:
        conn = http.client.HTTPSConnection(_HOST, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            status = response.status
            raw = response.read(_LIMIT + 1) if 200 <= status < 300 else b""
        finally:
            conn.close()
    except (OSError, http.client.HTTPException, ValueError):
        if not writing:
            raise ReadUnavailable(_BAD) from None
        raise ValueError(error) from None
    if not writing and (status in (408, 429) or status >= 500):
        raise ReadUnavailable("GoDaddy 暫時無法查詢或已達請求上限，請稍後再試。")
    refusal = Rejected if writing else ValueError
    if status in (401, 403):
        raise refusal(_AUTH)
    if status == 404:
        raise refusal("GoDaddy 帳戶查無此網域或無法讀取其 DNS 設定。")
    if status == 429:
        raise refusal("已達 GoDaddy 的請求上限，請稍後再試。")
    if writing and status in (400, 409, 422):
        raise Rejected("GoDaddy 未接受名稱伺服器變更，請檢查網域狀態與保護設定。")
    expected = {"GET": (200,), "PATCH": (200, 204), "PUT": (202,)}
    if status not in expected[method] or len(raw) > _LIMIT:
        raise ValueError(error)
    if method == "PATCH" and not raw.strip():
        return None
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, RecursionError):
        raise ValueError(error) from None
    # 非同步操作的 FAILED 狀態帶有 error 物件，交由下方核對，不向呼叫端傳遞原文。
    operation_result = method == "PUT" or path.startswith(_OPERATIONS)
    if value is None or (isinstance(value, dict) and ("errors" in value or "code" in value
                                                     or ("error" in value and not operation_result))):
        raise ValueError(error)
    return value


def verify(key: str, secret: str) -> None:
    """只讀取帳戶的一筆網域摘要，無法由讀取結果推定有寫入權限。"""
    data = _call(key, secret, _V1 + "?limit=1" if secret else _V3 + "?pageSize=1")
    items = data if secret else data.get("items") if isinstance(data, dict) else None
    if (not isinstance(items, list) or len(items) > 1
            or any(not isinstance(row, dict) or not isinstance(row.get("domain"), str)
                   or not row["domain"] for row in items)):
        raise ValueError(_BAD)


def _names(values, error):
    if not isinstance(values, list) or not 2 <= len(values) <= 13:
        raise ValueError(error)
    try:
        names = [normalize_domain(item) for item in values]
    except ValueError:
        raise ValueError(error) from None
    if len(set(names)) != len(names):
        raise ValueError(error)
    return names


def read(domain: str, key: str, secret: str) -> dict:
    """僅讀取本帳戶管理的網域，未要求代管帳戶或其他購物者身分。"""
    domain = normalize_domain(domain)
    data = _call(key, secret, (_V1 if secret else _V3) + "/" + domain)
    if (not isinstance(data, dict) or not isinstance(data.get("domain"), str)
            or data["domain"].lower().removesuffix(".") != domain):
        raise ValueError(_BAD)
    codes = data.get("registryStatusCodes", [])
    status = data.get("status")
    actions = data.get("actions") or []
    if (not isinstance(status, str) or (status != "ACTIVE" and status not in _PENDING)
            or data.get("holdRegistrar", False) is not False
            or data.get("deletedAt") or actions not in ([], ["DOMAIN_UPDATE_NAME_SERVERS"]) or not isinstance(codes, list)
            or any(not isinstance(c, str) or (c not in _ALLOWED_CODES and c != "PENDING_UPDATE") for c in codes)):
        raise ValueError(_INACTIVE)
    expires = data.get("expiresAt", data.get("expires"))
    if expires is not None:
        try:
            # Python 3.9 僅接受三位或六位秒數小數。
            text = re.sub(r"\.(\d+)(?=Z|[+-])", lambda m: "." + m[1][:6].ljust(6, "0"), str(expires))
            expiry = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except (ValueError, OverflowError):
            raise ValueError(_BAD) from None
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            raise ValueError(_INACTIVE)
    if status in _PENDING or "PENDING_UPDATE" in codes or actions:
        raise Pending("GoDaddy 正在更新網域設定，請等候變更完成。")
    # v1 DomainDetail 與 v3 Domain 都不保證提供 DNSSEC。缺少資訊時須另查父區 DS。
    dnssec = None
    for field in ("dnssecRecords", "dsRecords"):
        ds = data.get(field)
        if ds is not None:
            if not isinstance(ds, list):
                raise ValueError(_BAD)
            dnssec = bool(dnssec or ds)
    for field in ("dnssec", "dnssecEnabled"):
        if field in data:
            if type(data[field]) is not bool:
                raise ValueError(_BAD)
            dnssec = bool(dnssec or data[field])
    return dict(domain=domain, ns=_names(data.get("nameServers"), _BAD), dnssec=dnssec)


def _records(domain, key, secret):
    if secret:
        # 舊版回覆是陣列，沒有總筆數。再讀一筆以排除服務端截斷第一頁的情況。
        url = f"{_V1}/{domain}/records"
        items = _call(key, secret, url + "?offset=0&limit=100")
        if not isinstance(items, list) or not items or len(items) >= 100:
            raise ValueError(_IN_USE)
        if _call(key, secret, url + f"?offset={len(items)}&limit=1") != []:
            raise ValueError(_IN_USE)
    else:
        data = _call(key, secret, f"/v3/domains/zones/{domain}/dns-records?page=1&pageSize=100&totalRequired=true")
        if not isinstance(data, dict):
            raise ValueError(_BAD)
        items = data.get("items")
        links = data.get("links", [])
        if (not isinstance(items, list) or not items or type(data.get("totalItems")) is not int
                or data["totalItems"] != len(items) or type(data.get("totalPages")) is not int
                or data["totalPages"] != 1 or not isinstance(links, list)
                or any(not isinstance(link, dict) or link.get("rel") == "next" for link in links)):
            raise ValueError(_IN_USE)
    return items


def validate_new(domain: str, record: dict, key: str, secret: str) -> bool:
    """檢查全區並回傳是否需保留預設 DMARC。未知 DNSSEC 須先從父區核對 DS。"""
    domain = normalize_domain(domain)
    if not isinstance(record, dict) or record.get("domain") != domain:
        raise ValueError(_BAD)
    if record.get("dnssec") is not False:
        raise ValueError("網域已開啟 DNSSEC 或尚未確認 DS 紀錄，已停止切換。")
    ns = _names(record.get("ns"), _DEFAULT)
    if len(ns) != 2 or not all(re.fullmatch(r"ns[0-9]{1,3}\.domaincontrol\.com", n) for n in ns):
        raise ValueError(_DEFAULT)
    root_ns = set()
    dmarc = False
    for row in _records(domain, key, secret):
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k]
                                               for k in ("type", "name", "data")):
            raise ValueError(_IN_USE)
        kind, name = row["type"], row["name"].lower()
        if kind == "TXT" and name == "_dmarc" and not dmarc:
            # 僅接受官方預設值，允許 DNS TXT 外層引號及分號後的水平空白差異。
            text = row["data"]
            if text.startswith('"') and text.endswith('"'):
                text = text[1:-1]
            if re.split(r";[ \t]*", text) == re.split(r";[ \t]*", DEFAULT_DMARC):
                dmarc = True
                continue
        value = row["data"].lower().removesuffix(".")
        if name == "@":
            if kind == "NS" and value in ns:
                root_ns.add(value)
                continue
            if kind == "SOA" and value.split() and value.split()[0].removesuffix(".") in ns:
                continue
            if kind == "A" and value in ("parked", "3.33.130.190", "15.197.148.33"):
                continue
        if kind == "CNAME" and ((name == "www" and value in (domain, "@")) or
                                (name == "_domainconnect" and value == "_domainconnect.gd.domaincontrol.com")):
            continue
        raise ValueError(_IN_USE)
    if root_ns and root_ns != set(ns):
        raise ValueError(_IN_USE)
    return dmarc


def _operation_status(data, domain, op_id):
    if (not isinstance(data, dict) or data.get("domain") != domain or data.get("operationId") != op_id
            or not isinstance(data.get("type"), str)
            or not re.fullmatch(r"(?:(?:UPDATE|REPLACE|SET|CHANGE)_?NAME_?SERVERS?|NAME_?SERVERS?_?(?:UPDATE|CHANGE))",
                                data["type"].upper())):
        raise ValueError(_UNCERTAIN)
    status = data.get("status")
    error = data.get("error")
    if (status not in ("CONFIRMED", "EXECUTING", "COMPLETED", "FAILED")
            or (status == "FAILED" and (not isinstance(error, dict)
                or not all(isinstance(error.get(k), str) and error[k].strip()
                           for k in ("name", "correlationId", "message"))))
            or (status != "FAILED" and error is not None)
            or (status == "COMPLETED" and not isinstance(data.get("result"), dict))
            or (status != "COMPLETED" and data.get("result") is not None)):
        raise ValueError(_UNCERTAIN)
    return status


def operation(domain: str, operation_id: str, key: str, secret: str) -> str:
    """僅以原操作 ID 向固定 v3 端點查詢，不跟隨回覆內的連結。"""
    domain = normalize_domain(domain)
    if secret != "" or not isinstance(operation_id, str) or not _OP_ID.fullmatch(operation_id):
        raise ValueError(_UNCERTAIN)
    result = _call(key, secret, _OPERATIONS + operation_id)
    return _operation_status(result, domain, operation_id)


def set_ns(domain: str, ns: list[str], key: str, secret: str) -> str:
    """只送出已核對的 Cloudflare 委派。受理後仍須另用 read 確認實際 NS。"""
    domain = normalize_domain(domain)
    names = _assigned_ns(ns)
    if secret:
        result = _call(key, secret, f"{_V1}/{domain}", method="PATCH", payload={"nameServers": names})
        if result not in (None, {}):
            raise ValueError(_UNCERTAIN)
        return ""
    result = _call(key, secret, f"{_V3}/{domain}/nameservers", method="PUT", payload=names)
    op_id = result.get("operationId") if isinstance(result, dict) else None
    if not isinstance(op_id, str) or not _OP_ID.fullmatch(op_id):
        raise ValueError(_UNCERTAIN)
    # 初次回覆的 domain 是可選欄位，實際輪詢時必須核對網址和 ID。
    _operation_status({"domain": domain, **result}, domain, op_id)
    return op_id
