"""下載 GoDaddy 公開的非成人到期拍賣清單，僅在本機篩選候選網域。"""
import csv
import http.client
import io
import re
import socket
import time
import zipfile
import zlib

from .domain_scan import normalize_domain

_HOST = "inventory.auctions.godaddy.com"
_CSV = "expiring_service_no_adult_auctions.csv"
_MAX_DOWNLOAD = 64 * 1024 * 1024
_MAX_CSV = 256 * 1024 * 1024
_BAD_FORMAT = "GoDaddy 到期拍賣清單的檔案格式有誤，請稍後再試。"


def _download() -> io.BytesIO:
    # 固定主機及路徑，不跟隨轉址，也不在請求中附加篩選條件。
    conn = http.client.HTTPSConnection(_HOST, timeout=30)
    deadline = time.monotonic() + 90
    try:
        conn.request("GET", f"/{_CSV}.zip", headers={"User-Agent": "SerpWatch/1.0"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"GoDaddy 清單下載失敗（HTTP {response.status}），請稍後再試。")
        data = io.BytesIO()
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError
            chunk = response.read(min(256 * 1024, _MAX_DOWNLOAD + 1 - data.tell()))
            if not chunk:
                break
            data.write(chunk)
            if data.tell() > _MAX_DOWNLOAD:
                raise ValueError("GoDaddy 清單超過下載大小限制。")
        data.seek(0)
        return data
    except (TimeoutError, socket.timeout):
        raise ValueError("GoDaddy 清單下載逾時，請稍後再試。") from None
    except (OSError, http.client.HTTPException):
        raise ValueError("無法下載 GoDaddy 到期拍賣清單，請稍後再試。") from None
    finally:
        conn.close()


def _select(stream, terms: list[str], endings: tuple[str, ...], limit: int) -> list[str]:
    rows = csv.reader(stream, strict=True)
    header = [field.strip().lower() for field in next(rows, [])]
    if header.count("domain name") != 1:
        raise ValueError(_BAD_FORMAT)
    index = header.index("domain name")
    found = {}
    # 混合搜尋時保留不同後綴，避免前幾十筆 .com 排擠所有台灣網域。
    groups = (".com.tw", ".tw", ".com") if endings == (".com", ".tw") else ()
    representatives = {}
    for row in rows:
        if not row:
            continue
        if len(row) != len(header):
            raise ValueError(_BAD_FORMAT)
        # 讀至檔尾，讓 zipfile 驗證 CRC。達到上限後省略篩選及 IDNA 轉換。
        if len(found) >= limit and len(representatives) == len(groups):
            continue
        value = row[index].strip().lower().removesuffix(".")
        if not value.endswith(endings):
            continue
        group = next((g for g in groups if value.endswith(g)), "") if groups else ""
        if len(found) >= limit and group in representatives:
            continue
        if terms and not any(term in value for term in terms):
            continue
        try:
            name = normalize_domain(row[index])
        except ValueError:
            continue
        if group:
            representatives.setdefault(group, name)
        if len(found) < limit:
            found[name] = None
    if limit >= len(groups):
        for name in representatives.values():
            if name not in found:
                replace = next(key for key in reversed(found) if key not in representatives.values())
                del found[replace]
                found[name] = None
    return list(found)


def discover(terms: list[str], suffix: str, limit: int) -> list[str]:
    """依清單順序回傳不重複的候選網域，拍賣中不代表可直接註冊。"""
    if type(limit) is not int or limit < 1:
        raise ValueError("候選網域筆數必須是正整數。")
    if not isinstance(terms, list) or any(
        not isinstance(t, str) or not re.fullmatch(r"[A-Za-z0-9-]+", t.strip()) for t in terms
    ):
        raise ValueError("網域片段請使用英文字母、數字或連字號。")
    terms = [t.strip().lower() for t in terms]
    if not isinstance(suffix, str) or not suffix.isascii():
        raise ValueError("請輸入有效的網域後綴，例如 com 或 com.tw。")
    suffix = suffix.strip().lower()
    endings = ("",)
    if suffix == "priority":
        endings = (".com", ".tw")
    elif suffix:
        try:
            endings = (normalize_domain("x." + suffix.removeprefix("."))[1:],)
        except ValueError:
            raise ValueError("請輸入有效的網域後綴，例如 com 或 com.tw。") from None

    data = _download()
    try:
        with zipfile.ZipFile(data) as archive:
            items = archive.infolist()
            if len(items) != 1 or items[0].filename != _CSV:
                raise ValueError(_BAD_FORMAT)
            item = items[0]
            if item.file_size > _MAX_CSV:
                raise ValueError("GoDaddy 清單超過解壓縮大小限制。")
            if item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
                raise ValueError(_BAD_FORMAT)
            with archive.open(item) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
                return _select(text, terms, endings, limit)
    except (zipfile.BadZipFile, csv.Error, zlib.error, UnicodeError, EOFError, OSError, RuntimeError):
        raise ValueError(_BAD_FORMAT) from None
