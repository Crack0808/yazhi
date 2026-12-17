"""透過 HTTPS 和應用程式密碼存取 WordPress。只傳送一次，不自動轉址。"""
import base64
from html import escape, unescape
import http.client
import ipaddress
import json
import re
import socket
from time import monotonic
from urllib.parse import quote, unquote, urlsplit

from .domain_scan import normalize_domain
from .publish_transport import valid_result_url


_BAD_SITE = "請填寫公開的 WordPress HTTPS 站址，可包含子目錄，請勿附上帳密、參數或片段。"
_BAD_HOST = "WordPress 站址必須解析到公開網路位址。"
_BAD_REPLY = "無法確認 WordPress 的回應，請先至網站後台核對。"
_BAD_POST = "無法確認同站的公開文章與網址，請先至 WordPress 後台核對。"
_POST_FIELDS = "?context=edit&_fields=id,type,status,link,password"
_LIMIT = 2 * 1024 * 1024
_TIMEOUT = 20


class _PrivateAddress(ValueError):
    pass


def _public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_reserved or ip.is_multicast:
        return False
    if ip.version == 6:
        return not ip.is_site_local and ip.sixtofour is None and ip.teredo is None
    return True


def normalize_site(url: str) -> str:
    """只整理站址。每次真正連線前另行檢查 DNS 結果。"""
    if not isinstance(url, str):
        raise ValueError(_BAD_SITE)
    url = url.strip()
    if not valid_result_url(url) or "?" in url or "#" in url:
        raise ValueError(_BAD_SITE)
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.port not in (None, 443):
            raise ValueError
        host = parts.hostname.encode("idna").decode("ascii").lower().removesuffix(".")
        if ":" in host or re.fullmatch(r"[0-9.]+", host):
            if not _public_ip(host):
                raise ValueError
            if ":" in host:
                host = f"[{host}]"
        else:
            host = normalize_domain(host)
            if host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
                raise ValueError
        path = parts.path.rstrip("/")
        segments = []
        for segment in path.split("/")[1:]:
            text = unquote(segment, errors="strict")
            if text in ("", ".", "..") or re.search(r"[/\\%?#\x00-\x1f\x7f]", text):
                raise ValueError
            segments.append(quote(text, safe="-._~"))
    except ValueError:
        raise ValueError(_BAD_SITE) from None
    return f"https://{host}" + "".join("/" + part for part in segments)


def _connect_public(address, timeout, source_address=None):
    """固定連線至這次驗證過的 IP，避免驗證後再次解析網域。"""
    targets = socket.getaddrinfo(*address, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not targets or not all(_public_ip(target[4][0]) for target in targets):
        raise _PrivateAddress
    deadline = monotonic() + timeout
    for family, socktype, proto, _, endpoint in targets:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(remaining)
            sock.connect(endpoint)
            return sock
        except OSError:
            if sock is not None:
                sock.close()
    raise OSError


def _request(site: str, username: str, password: str, route: str, payload=None) -> dict:
    if (not isinstance(username, str) or not isinstance(password, str)
            or not username.strip() or not password.strip() or ":" in username
            or re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", username + password)):
        raise ValueError("請填寫 WordPress 使用者名稱與應用程式密碼。")
    password = password.replace(" ", "")
    basic = base64.b64encode(f"{username.strip()}:{password}".encode()).decode("ascii")
    parts = urlsplit(site)
    headers = {"Accept": "application/json", "Authorization": "Basic " + basic,
               "User-Agent": "SerpWatch/1.0"}
    method, body = "GET", None
    if payload is not None:
        method = "POST"
        headers["Content-Type"] = "application/json; charset=utf-8"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        conn = http.client.HTTPSConnection(parts.hostname, port=443, timeout=_TIMEOUT)
        # 僅替換這條連線的 TCP 建立方式，保留原網域做 TLS 憑證驗證、SNI 和 Host。
        conn._create_connection = _connect_public
        try:
            conn.request(method, parts.path + "/wp-json/wp/v2/" + route, body=body, headers=headers)
            with conn.getresponse() as response:
                status = response.status
                raw = response.read(_LIMIT + 1) if status in (200, 201) else b""
        finally:
            conn.close()
    except (OSError, http.client.HTTPException, OverflowError):
        raise ValueError("無法連線至 WordPress，請檢查站址、網路與 HTTPS 憑證。") from None
    except _PrivateAddress:
        raise ValueError(_BAD_HOST) from None
    except ValueError:
        raise ValueError(_BAD_REPLY) from None
    if status in (401, 403):
        raise ValueError("WordPress 拒絕授權，請核對使用者名稱、應用程式密碼與發文權限。")
    if 300 <= status < 400:
        raise ValueError("WordPress 要求轉址，請改填轉址後的 HTTPS 站址並重新驗證。")
    if status == 404:
        raise ValueError("找不到 WordPress REST API 或指定文章，請核對站址與永久連結設定。")
    if len(raw) > _LIMIT or status not in (200, 201):
        raise ValueError(_BAD_REPLY)
    try:
        result = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ValueError(_BAD_REPLY) from None
    if not isinstance(result, dict):
        raise ValueError(_BAD_REPLY)
    # 即使遠端回傳了認證內容，也不能把它當作顯示名稱或文章網址儲存。
    for field in ("name", "link"):
        value = result.get(field)
        if isinstance(value, str):
            value = unquote(value).replace(" ", "")
            if password in value or basic in value:
                raise ValueError(_BAD_REPLY)
    return result


def verify_site(site: str, username: str, password: str) -> str:
    data = _request(normalize_site(site), username, password,
                    "users/me?context=edit&_fields=name,capabilities")
    caps, name = data.get("capabilities"), data.get("name")
    if not isinstance(caps, dict) or caps.get("publish_posts") is not True:
        raise ValueError("無法確認此 WordPress 帳號有發布文章的權限。")
    if (not isinstance(name, str) or not name.strip() or len(name) > 250
            or re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", name)):
        raise ValueError(_BAD_REPLY)
    return name.strip()


def _receipt(site: str, requested_id: int, data: dict) -> dict:
    post_id, url = data.get("id"), data.get("link")
    if (type(post_id) is not int or post_id < 1 or requested_id not in (0, post_id)
            or data.get("status") != "publish" or data.get("type", "post") != "post"
            or data.get("password", "") != "" or not valid_result_url(url) or "#" in url):
        raise ValueError(_BAD_POST)
    # 支援自訂永久連結和 WordPress 預設的 /?p=編號，排除預覽、後台或不同站台。
    path, separator, query = url.partition("?")
    try:
        base = normalize_site(path)
    except ValueError:
        raise ValueError(_BAD_POST) from None
    if separator:
        if base not in (site, site + "/index.php") or query != f"p={post_id}":
            raise ValueError(_BAD_POST)
    elif (not base.startswith(site + "/") or base == site + "/index.php"
          or base[len(site) + 1:].split("/")[0].lower() in ("wp-admin", "wp-json", "wp-login.php")):
        raise ValueError(_BAD_POST)
    # 回傳已驗證的 ASCII 主機，避免瀏覽器與 Python 對國際化網域有不同解讀。
    return {"post_id": post_id, "url": urlsplit(url)._replace(netloc=urlsplit(site).netloc).geturl()}


def read_post(site: str, username: str, password: str, post_id: int, *, expected=None) -> dict:
    """依後台編號核對已發表文章，不會再次送出發文請求。"""
    if type(post_id) is not int or post_id < 1:
        raise ValueError("請填寫有效的 WordPress 文章編號。")
    site = normalize_site(site)
    fields = _POST_FIELDS + (",title.raw,content.raw" if expected else "")
    data = _request(site, username, password, f"posts/{post_id}" + fields)
    if expected:
        # 逾時後輸入錯誤的文章 ID，不能讓後續更新覆寫另一篇文章。
        for key, value in (("title", _plain(expected[0])), ("content", _paragraphs(expected[1]))):
            actual = data.get(key)
            raw = actual.get("raw") if isinstance(actual, dict) else None
            if not isinstance(raw, str) or unescape(raw.strip()) != unescape(value):
                raise ValueError("WordPress 文章標題或內文與本機稿件不符，請再次核對編號及內容。")
    return _receipt(site, post_id, data)


def _plain(text: str) -> str:
    # 保留純文字，避免 WordPress 將中括號內容解讀成外掛短代碼。
    return escape(text).replace("[", "&#91;").replace("]", "&#93;")


def _paragraphs(body):
    lines = body.strip().replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = re.split(r"\n(?:[ \t]*\n)+", lines)
    return "\n\n".join("<p>" + _plain(p).replace("\n", "<br>") + "</p>" for p in paragraphs)


def publish_post(site: str, username: str, password: str, title: str, body: str, post_id: int = 0) -> dict:
    """沒有編號才建立新文章。更新失敗時絕不改為新增。"""
    if type(post_id) is not int or post_id < 0:
        raise ValueError("請填寫有效的 WordPress 文章編號。")
    site = normalize_site(site)
    for text in (title, body):
        if not isinstance(text, str) or not text.strip() or re.search(r"[\x00\ud800-\udfff]", text):
            raise ValueError("請填寫有效的文章標題與內文。")
    content = _paragraphs(body)
    payload = {"title": _plain(title.strip()), "content": content, "status": "publish"}
    route = f"posts/{post_id}" if post_id else "posts"
    data = _request(site, username, password, route + _POST_FIELDS, payload)
    return _receipt(site, post_id, data)
