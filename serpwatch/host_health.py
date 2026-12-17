"""僅由工作台按需核對單一已追蹤的自有公開頁面。"""
import http.client
from urllib.parse import quote, urlsplit

from .classify import matches_owned, normalize_url
from .domain_wp import _connect_public, normalize_site
from .publish_transport import valid_result_url


_NOT_OWNED = "只能檢查本客戶已追蹤且標記為可控的公開建頁平台 HTTPS 網址，請移除帳密、參數與片段。"


def eligible(client, task) -> bool:
    """可控標記優先。自有範圍必須包含實際作品的主機或網站路徑。"""
    from .hosts import match_service

    if (not client or not task or task.get("client_id") != client["id"] or task.get("kind") != "new"
            or task.get("tracking") != 1 or task.get("status") == "dropped"):
        return False
    url = task.get("url")
    # normalize_url 會去掉分號後的路徑參數，避免把不同頁面誤認為同一網址。
    if not valid_result_url(url) or ";" in url:
        return False
    try:
        # 沿用既有的 HTTPS、443、無帳密參數及安全路徑檢查。請求仍保留原網址的尾斜線。
        site = normalize_site(url)
        service = match_service(url)
        if not service or not urlsplit(url).netloc.isascii() or match_service(site) != service:
            return False
        key = normalize_url(url)
        labels = [value for ref, value in client.get("labels", {}).items() if normalize_url(ref) == key]
        if labels:
            return all(label == "owned" for label in labels)
        if url in client.get("task_owned_urls", []):
            return True
        for pattern in client.get("owned_domains", []):
            source = pattern if "://" in pattern else "https://" + pattern
            if (";" not in source and valid_result_url(source) and match_service(source) == service
                    and matches_owned(key, pattern)):
                return True
        return False
    except ValueError:
        return False


def _task(app, client_id, task_id):
    with app.lock:
        app.refresh_config()
        client = app.cfg.find(client_id)
        task = app.planner.get(task_id)
        if not eligible(client, task):
            raise ValueError(_NOT_OWNED)
        return task


def _probe(url):
    parts = urlsplit(url)
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    try:
        conn = http.client.HTTPSConnection(parts.hostname, port=443, timeout=8)
        conn._create_connection = _connect_public
        try:
            conn.request("HEAD", path, headers={"User-Agent": "SerpWatch/1.0"})
            with conn.getresponse() as response:
                code = response.status
        finally:
            conn.close()
    except (OSError, http.client.HTTPException, ValueError, OverflowError):
        return "無法確認公開連線，請核對網址、DNS 與 HTTPS。"
    if code == 204:
        return "HTTP 204，伺服器回覆無內容，請開啟頁面確認。"
    if 200 <= code < 300:
        return f"HTTP {code}，網址有回應，尚未核對頁面內容。"
    if 300 <= code < 400:
        return f"HTTP {code}，網址要求轉址，未跟隨。請核對最終公開網址。"
    detail = {
        401: "可能需要登入，請核對公開權限。",
        403: "伺服器拒絕存取，請核對公開權限。",
        404: "目前找不到頁面，請核對網址。",
        405: "網站不接受 HEAD 檢查，請以瀏覽器確認。",
        410: "伺服器表示此網址已不再提供，請至平台核對。",
    }
    return f"HTTP {code}，" + detail.get(code, "目前無法確認頁面狀態。")


def check(app, client_id: str, task_id: int) -> str:
    """不接受前端提供的網址。連線前後核對相同客戶、任務和頁面。"""
    if type(task_id) is not int or not 0 < task_id < 2**63:
        raise ValueError(_NOT_OWNED)
    task = _task(app, client_id, task_id)
    message = _probe(task["url"])
    if task != _task(app, client_id, task_id):
        raise ValueError("檢查期間任務已變更，請重新整理後再試。")
    return message
