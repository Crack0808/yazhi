"""Small HTTPS client for fixed provider endpoints. Never follow redirects with credentials."""
import http.client
import json
from urllib.parse import urlencode, urlsplit


class APIError(Exception):
    def __init__(self, status=0, data=None):
        self.status = status
        self.data = data if isinstance(data, dict) else {}
        super().__init__("平台連線失敗" if not status else f"平台回應 HTTP {status}")


def request(method, url, *, token="", params=None, form=None, json_body=None, headers=None, timeout=30,
            max_bytes=1048576):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.port not in (443, None) or parsed.fragment):
        raise APIError()
    path = parsed.path or "/"
    query = "&".join(filter(None, (parsed.query, urlencode(params or {}))))
    if query:
        path += "?" + query
    values = {"Accept": "application/json", "User-Agent": "SerpWatch/1.0"}
    if token:
        values["Authorization"] = "Bearer " + token
    body = None
    if form is not None:
        values["Content-Type"] = "application/x-www-form-urlencoded"
        body = urlencode(form).encode()
    elif json_body is not None:
        values["Content-Type"] = "application/json"
        body = json.dumps(json_body, ensure_ascii=False).encode()
    values.update(headers or {})
    conn = http.client.HTTPSConnection(parsed.hostname, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=values)
        response = conn.getresponse()
        raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise APIError()
        try:
            data = json.loads(raw) if raw.strip() else {}
        except (ValueError, RecursionError):
            if 200 <= response.status < 300:
                raise APIError() from None
            data = {}
        if not 200 <= response.status < 300:
            raise APIError(response.status, data)
        if not isinstance(data, dict):
            raise APIError()
        return data, {k.lower(): v for k, v in response.getheaders()}
    except (OSError, ValueError, http.client.HTTPException):
        raise APIError() from None
    finally:
        conn.close()
