"""只讀取 Wikidata 的建站工具目錄。官網名稱只供人工核對，不代表發布權限或託管網域。"""
import re
from urllib.parse import urlsplit

from .direct_http import APIError, request
from .domain_scan import normalize_domain

_ENDPOINT = "https://query.wikidata.org/sparql"
_QUERY = """SELECT DISTINCT ?item ?label ?site WHERE {
  ?item wdt:P31 wd:Q1625990 ; wdt:P856 ?site ; rdfs:label ?label .
  FILTER(LANG(?label) IN ("en", "zh", "zh-hant", "zh-tw"))
  FILTER NOT EXISTS { ?item wdt:P576 ?end }
} ORDER BY ?item ?label ?site LIMIT 400"""
_LANGS = ("zh-tw", "zh-hant", "zh", "en")
_ENTITY = re.compile(r"https?://www\.wikidata\.org/entity/(Q[1-9][0-9]{0,11})")
_RESERVED = {"localhost", "local", "internal", "localdomain", "home", "lan", "arpa", "onion",
             "invalid", "example", "test", "alt"}


def _field(row, key, kind):
    field = row.get(key)
    if not isinstance(field, dict) or field.get("type") != kind or not isinstance(field.get("value"), str):
        raise ValueError
    return field["value"]


def _candidate(row):
    entity = _ENTITY.fullmatch(_field(row, "item", "uri"))
    name = _field(row, "label", "literal")
    lang = row["label"].get("xml:lang")
    if (not entity or lang not in _LANGS or not name or len(name) > 100 or not name[0].isalnum()
            or not name.isprintable() or any(c in name for c in "<>\\") or "://" in name):
        raise ValueError
    site = _field(row, "site", "uri")
    if len(site) > 2048 or not site.isprintable() or "\\" in site or any(c.isspace() for c in site):
        raise ValueError
    parts = urlsplit(site)
    if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
            or ":" in parts.netloc or "[" in parts.netloc or parts.query or parts.fragment):
        raise ValueError
    # normalize_domain 拒絕數字 IP、單一標籤和不合法的 IDNA。絕不對該名稱做 DNS 或 HTTP 請求。
    domain = normalize_domain(parts.hostname).removeprefix("www.")
    if "." not in domain or domain.rsplit(".", 1)[1] in _RESERVED:
        raise ValueError
    priority = (_LANGS.index(lang), parts.scheme != "https", not domain.endswith(".com"), domain, name)
    return priority, {"id": entity[1], "name": name.strip(), "domain": domain}


def discover() -> list[dict]:
    """以固定查詢取得至多 100 個待確認項目，不接收客戶、關鍵字或其他查詢參數。"""
    try:
        # 共用 HTTPS 客戶端不跟隨轉址，且最多接收 1 MiB。
        data, _ = request("GET", _ENDPOINT, params={"query": _QUERY, "format": "json"}, timeout=10,
                          headers={"Accept": "application/sparql-results+json",
                                   "User-Agent": "SerpWatch/1.0 (Wikidata public website builder directory)"})
    except APIError as exc:
        if exc.status == 429:
            raise ValueError("Wikidata 已限制查詢次數，請稍後再試。") from None
        raise ValueError("暫時無法讀取 Wikidata 建站工具目錄，請檢查網路或稍後再試。") from None
    results = data.get("results") if isinstance(data, dict) else None
    rows = results.get("bindings") if isinstance(results, dict) else None
    if not isinstance(rows, list) or len(rows) > 400:
        raise ValueError("Wikidata 建站工具目錄格式不符，請稍後再試。")
    by_id = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            priority, item = _candidate(row)
        except ValueError:
            continue
        qid = item["id"]
        if qid not in by_id or priority < by_id[qid][0]:
            by_id[qid] = priority, item
    if not by_id:
        raise ValueError("Wikidata 尚未傳回有效的建站工具，請稍後再試。")
    unique = {}
    for _, item in sorted(by_id.values(), key=lambda pair: (pair[0], pair[1]["id"])):
        unique.setdefault(item["domain"], item)
    return sorted(unique.values(), key=lambda item: (item["name"].casefold(), item["id"]))[:100]
