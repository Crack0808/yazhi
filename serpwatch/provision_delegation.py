"""只讀取 Google Public DNS 的公開結果，不修改 DNS 或 DNSSEC 設定。"""
import base64
import hashlib
import re

from .direct_http import APIError, request
from .domain_scan import normalize_domain


_RESOLVE = "https://dns.google/resolve"
_UNKNOWN = "無法確認父區沒有 DNSSEC DS 紀錄，已暫停變更名稱伺服器，請稍後再試。"
_PRESENT = "父區仍有 DNSSEC DS 紀錄，已暫停變更名稱伺服器，請先核對 DNSSEC 設定。"
_ERRORS = (APIError, OSError, ValueError, TypeError, KeyError, IndexError, OverflowError)
_BASE32HEX = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", "0123456789ABCDEFGHIJKLMNOPQRSTUV")


def _name(value) -> str:
    if not isinstance(value, str) or ".." in value or not re.fullmatch(r"[A-Za-z0-9.-]+", value):
        raise ValueError
    return value.lower().removesuffix(".")


def _query(domain: str, kind: str) -> tuple:
    # cd=0 由解析器驗證 DNSSEC。DS 查詢另要求附上否定證明，不傳送用戶端子網。
    params = {"name": domain, "type": kind, "cd": 0, "do": int(kind == "DS"), "edns_client_subnet": "0.0.0.0/0"}
    data, _ = request("GET", _RESOLVE, params=params, timeout=10)
    qtype = 43 if kind == "DS" else 2
    if (not isinstance(data, dict) or type(data.get("Status")) is not int or data["Status"] != 0
            or data.get("TC") is not False or data.get("CD") is not False or type(data.get("AD")) is not bool
            or data.get("RA") is not True or data.get("RD") is not True or "EDE" in data
            or not re.fullmatch(r"(?:Response from [a-fA-F0-9.:]+)?", data.get("Comment", ""))
            or not isinstance(data.get("Question"), list) or len(data["Question"]) != 1):
        raise ValueError
    question = data["Question"][0]
    if (not isinstance(question, dict) or _name(question["name"]) != domain
            or type(question["type"]) is not int or question["type"] != qtype):
        raise ValueError
    answer, authority = data.get("Answer", []), data.get("Authority", [])
    for section in (answer, authority, data.get("Additional", [])):
        if not isinstance(section, list):
            raise ValueError
        for rr in section:
            if (not isinstance(rr, dict) or type(rr.get("type")) is not int or rr["type"] in (5, 39)
                    or type(rr.get("TTL")) is not int or rr["TTL"] <= 0
                    or not isinstance(rr.get("data"), str) or not rr["data"].strip()
                    or not _name(rr["name"]) or (section is not answer and rr["type"] == 43)):
                raise ValueError
    return data["AD"], answer, authority


def _digest(name: str, iterations: int, salt: bytes) -> str:
    """RFC 5155 §5 的 DNS 名稱雜湊。Python 3.9 尚無 b32hexencode。"""
    value = b"".join(bytes([len(part)]) + part.encode("ascii") for part in name.split(".")) + b"\0"
    for _ in range(iterations + 1):
        value = hashlib.sha1(value + salt).digest()
    return base64.b32encode(value).decode("ascii").translate(_BASE32HEX)


def _nsec3(domain: str, zone: str, rows: list, authenticated: bool) -> bool:
    records = {}
    params = None
    for rr in rows:
        owner, _, parent = _name(rr["name"]).partition(".")
        owner = owner.upper()
        algorithm, flags, rounds, salt, end, *types = rr["data"].upper().split()
        if (parent != zone or owner in records or algorithm != "1" or flags not in ("0", "1")
                or not re.fullmatch("[0-9A-V]{32}", owner) or not re.fullmatch("[0-9A-V]{32}", end)
                or not re.fullmatch("[0-9]{1,3}", rounds) or int(rounds) > 150
                or not re.fullmatch(r"-|(?:[A-F0-9]{2}){1,255}", salt)):
            return False
        current = (int(rounds), b"" if salt == "-" else bytes.fromhex(salt))
        if params and current != params:
            return False
        params = current
        records[owner] = (end, flags, set(types))

    # RFC 5155 §8.6、§9.2。Opt-Out 覆蓋未簽署委派時 AD 會清除，
    # 必須同時找到最近已證實的祖先，及涵蓋下一層名稱的 Opt-Out 區間。
    name, closer = domain, None
    while True:
        hashed = _digest(name, *params)
        if hashed in records:
            types = records[hashed][2]
            if name == domain:
                return authenticated and "NS" in types and not types.intersection({"DS", "CNAME", "SOA"})
            if "DNAME" in types or ("NS" in types and "SOA" not in types) or (name == zone and "SOA" not in types):
                return False
            for start, (end, flag, _) in records.items():
                covered = start < closer < end if start < end else closer > start or closer < end
                if flag == "1" and covered:
                    return True
            return False
        if name == zone:
            return False
        name, closer = name.split(".", 1)[1], hashed


def _denial(domain: str, authenticated: bool, authority: list) -> bool:
    # 信任固定 HTTPS 解析器的 DNSSEC 驗證，另核對父區、證明範圍與簽章的涵蓋類型。
    soa, = [rr for rr in authority if rr["type"] == 6]
    zone = _name(soa["name"])
    fields = soa["data"].split()
    if not domain.endswith("." + zone) or len(fields) != 7 or not all(x.isdigit() for x in fields[2:]):
        return False
    signed = set()
    for rr in authority:
        if rr["type"] == 46:
            fields = rr["data"].split()
            owner = _name(rr["name"])
            if (len(fields) < 9 or _name(fields[7]) != zone or not all(x.isdigit() for x in fields[1:7])
                    or fields[2] != str(len(owner.split(".")))):
                return False
            signed.add((owner, fields[0].upper()))
        elif rr["type"] not in (6, 47, 50):
            return False
    proofs = [rr for rr in authority if rr["type"] in (47, 50)]
    if not proofs or (zone, "SOA") not in signed:
        return False
    if len(proofs) == 1 and proofs[0]["type"] == 47:
        types = set(proofs[0]["data"].upper().split()[1:])
        return (authenticated and _name(proofs[0]["name"]) == domain and (domain, "NSEC") in signed
                and "NS" in types and not types.intersection({"DS", "CNAME", "SOA"}))
    return (all(rr["type"] == 50 and (_name(rr["name"]), "NSEC3") in signed for rr in proofs)
            and _nsec3(domain, zone, proofs, authenticated))


def no_ds(domain: str) -> None:
    """僅在取得父區無 DS 的有效否定回覆時放行。任何疑義都停止切換。"""
    try:
        domain = normalize_domain(domain)
        authenticated, answers, authority = _query(domain, "DS")
        if not answers and _denial(domain, authenticated, authority):
            return
        present = any(rr["type"] == 43 and _name(rr["name"]) == domain for rr in answers)
    except _ERRORS:
        raise ValueError(_UNKNOWN) from None
    raise ValueError(_PRESENT if present else _UNKNOWN)


def delegated(domain: str, ns: list[str]) -> bool:
    """只有該網域的公開 NS 集合完全相符才視為已生效。"""
    try:
        domain = normalize_domain(domain)
        if not isinstance(ns, list) or not ns:
            return False
        expected = {normalize_domain(name) for name in ns}
        if len(expected) != len(ns):
            return False
        _, answers, _ = _query(domain, "NS")
        found = set()
        for rr in answers:
            if _name(rr["name"]) != domain:
                return False
            if rr["type"] == 46 and rr["data"].upper().startswith("NS "):
                continue
            if rr["type"] != 2:
                return False
            found.add(normalize_domain(_name(rr["data"])))
        return found == expected
    except _ERRORS:
        return False
