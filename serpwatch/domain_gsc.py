"""Google Search Console 服務帳戶授權、網址檢查與 Sitemap 提交。"""
import base64
import json
import os
import re
import subprocess
import tempfile
import time
from urllib.parse import quote, urlsplit

from .direct_http import APIError, request
from .domain_scan import normalize_domain
from .domain_wp import normalize_site
from .publish_transport import valid_result_url

_TOKEN = "https://oauth2.googleapis.com/token"
_SCOPE = "https://www.googleapis.com/auth/webmasters"
_SITES = "https://www.googleapis.com/webmasters/v3/sites/"
_INSPECT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
_BAD_KEY = "請提供有效的 Google 服務帳戶 JSON，須包含服務帳戶信箱與未加密的私密金鑰。"
_BAD_PROP = "請確認 Search Console 資源涵蓋此站址，可填 HTTPS 網址前置字元或 sc-domain:example.com。"
_BAD_URL = "請使用此 Search Console 資源涵蓋的完整 HTTPS 網址。"
_ACCESS = "請確認已啟用 Search Console API，並將服務帳戶設為該資源的完整使用者或擁有者。"
_BAD_REPLY = "無法確認 Search Console 的回覆，請稍後再試。"


def _property(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(_BAD_PROP)
    value = value.strip()
    try:
        if value.startswith("sc-domain:"):
            return "sc-domain:" + normalize_domain(value[len("sc-domain:"):])
        return normalize_site(value) + "/"
    except ValueError:
        raise ValueError(_BAD_PROP) from None


def _covers(prop: str, url: str) -> bool:
    """驗證主機及路徑邊界，拒絕跨站、夾帶帳密、上層路徑與編碼斜線。"""
    if not valid_result_url(url) or "#" in url:
        return False
    try:
        path = url.partition("?")[0]
        target = normalize_site(path)
    except ValueError:
        return False
    if prop.startswith("sc-domain:"):
        host = urlsplit(target).hostname
        domain = prop[len("sc-domain:"):]
        return host == domain or host.endswith("." + domain)
    if not urlsplit(path).path or path.endswith("/"):
        target += "/"
    return target.startswith(prop)


def _credentials(data: dict) -> dict:
    if not isinstance(data, dict) or data.get("type", "service_account") != "service_account":
        raise ValueError(_BAD_KEY)
    email, key = data.get("client_email"), data.get("private_key")
    if (not isinstance(email, str) or len(email) > 254
            or not re.fullmatch(r"[a-zA-Z0-9._+-]+@(?:[a-zA-Z0-9-]+\.)*gserviceaccount\.com", email)
            or not isinstance(key, str) or len(key) > 16384
            or not re.fullmatch(r"-----BEGIN ((?:RSA )?PRIVATE KEY)-----\r?\n[A-Za-z0-9+/\r\n]+"
                                r"={0,2}\r?\n-----END \1-----(?:\r?\n)?", key)):
        raise ValueError(_BAD_KEY)
    return {"client_email": email, "private_key": key}


def _base64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _assertion(grant: dict, write: bool) -> str:
    credentials = _credentials(grant)
    now = int(time.time())
    claims = {"iss": credentials["client_email"], "scope": _SCOPE if write else _SCOPE + ".readonly",
              "aud": _TOKEN, "iat": now, "exp": now + 300}
    header = _base64(b'{"alg":"RS256","typ":"JWT"}')
    unsigned = header + "." + _base64(json.dumps(claims, separators=(",", ":")).encode("ascii"))
    try:
        # macOS 的 TemporaryFile 建立後已解除檔名連結。子程序只繼承這個金鑰描述符。
        with tempfile.TemporaryFile() as pem:
            fd = pem.fileno()
            os.fchmod(fd, 0o600)
            pem.write(credentials["private_key"].encode("ascii"))
            pem.seek(0)
            signed = subprocess.run(
                ["/usr/bin/openssl", "dgst", "-sha256", "-binary", "-passin", "pass:", "-sign", f"/dev/fd/{fd}"],
                input=unsigned.encode("ascii"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={"OPENSSL_CONF": os.devnull}, pass_fds=(fd,), timeout=5, check=True,
            )
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("無法簽署 Google 授權請求，請檢查服務帳戶金鑰和本機 OpenSSL。") from None
    if not signed.stdout:
        raise ValueError(_BAD_KEY)
    return unsigned + "." + _base64(signed.stdout)


def _google(grant: dict, method: str, endpoint: str, **kwargs) -> dict:
    # 不讀取憑證檔中提供的 token_uri、檔案路徑或其他自訂端點。
    form = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": _assertion(grant, write=method == "PUT")}
    try:
        auth, _ = request("POST", _TOKEN, form=form, timeout=15)
    except (APIError, OSError, ValueError):
        raise ValueError("Google 服務帳戶授權失敗，請確認金鑰、電腦時間及網路連線。") from None
    token = auth.get("access_token") if isinstance(auth, dict) else None
    if (not isinstance(token, str) or len(token) > 8192 or not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token)
            or auth.get("token_type", "Bearer") != "Bearer" or "error" in auth):
        raise ValueError("未取得有效的 Google 存取權杖，請確認服務帳戶授權。")
    try:
        data, _ = request(method, endpoint, token=token, timeout=20, **kwargs)
    except APIError as exc:
        if exc.status in (401, 403, 404):
            raise ValueError(_ACCESS) from None
        if exc.status == 429:
            raise ValueError("已達 Search Console 查詢上限，請稍後再試。") from None
        raise ValueError(_BAD_REPLY) from None
    except (ValueError, OSError):
        raise ValueError(_BAD_REPLY) from None
    if not isinstance(data, dict) or "error" in data:
        raise ValueError(_BAD_REPLY)
    return data


def verify(site: str, prop: str, raw_json: str) -> dict:
    """核對網站與服務帳戶的權限。回傳值包含金鑰，僅供受保護的本機儲存。"""
    site = normalize_site(site) + "/"
    if not isinstance(prop, str):
        raise ValueError(_BAD_PROP)
    prop = _property(prop.strip() or site)
    if not _covers(prop, site):
        raise ValueError(_BAD_PROP)
    if not isinstance(raw_json, str) or len(raw_json) > 65536:
        raise ValueError(_BAD_KEY)
    try:
        data = json.loads(raw_json)
    except (ValueError, RecursionError):
        raise ValueError(_BAD_KEY) from None
    grant = dict(_credentials(data), prop=prop)
    resource = _google(grant, "GET", _SITES + quote(prop, safe=""))
    if resource.get("siteUrl") != prop or resource.get("permissionLevel") not in ("siteOwner", "siteFullUser"):
        raise ValueError(_ACCESS)
    return grant


def _checked_property(grant: dict, url: str) -> str:
    prop = _property(grant.get("prop") if isinstance(grant, dict) else None)
    if not _covers(prop, url):
        raise ValueError(_BAD_URL)
    return prop


def inspect(grant: dict, url: str) -> dict:
    """只解讀 Google 索引版本的判定，不以可爬取或即時測試結果推定收錄。"""
    prop = _checked_property(grant, url)
    data = _google(grant, "POST", _INSPECT,
                   json_body={"inspectionUrl": url, "siteUrl": prop, "languageCode": "zh-TW"})
    result = data.get("inspectionResult")
    if not isinstance(result, dict) or not isinstance(result.get("indexStatusResult", {}), dict):
        raise ValueError(_BAD_REPLY)
    verdict = result.get("indexStatusResult", {}).get("verdict")
    if verdict == "PASS":
        return {"status": "indexed", "detail": "Google 已收錄此網址。"}
    if verdict == "NEUTRAL":
        return {"status": "excluded", "detail": "Google 已將此網址排除在索引外。"}
    if verdict == "FAIL":
        return {"status": "excluded", "detail": "Google 回報索引錯誤，請到 Search Console 查閱原因。"}
    return {"status": "unknown", "detail": "Google 尚未提供明確的收錄結果。"}


def submit(grant: dict, sitemap_url: str) -> None:
    """只提交 Sitemap，不代表已抓取或已收錄。"""
    prop = _checked_property(grant, sitemap_url)
    endpoint = _SITES + quote(prop, safe="") + "/sitemaps/" + quote(sitemap_url, safe="")
    if _google(grant, "PUT", endpoint):
        raise ValueError("無法確認 Sitemap 提交結果，請到 Search Console 核對。")
