"""透過受限 SSH 命令控制自有 VPS，再從本機驗證 DNS、TLS 和部署識別碼。"""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import socket
import subprocess
from urllib.parse import urlsplit

from .domain_scan import normalize_domain
from .domain_wp import normalize_site
from .provision_dns import validate_ip

_BAD = "主機回覆不符，請檢查 SSH 專用命令與建站工具版本。"
_COMMAND = "/usr/bin/python3 -I /opt/serpwatch-site/host.py"


def settings(alias, network):
    alias = alias.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", alias):
        raise ValueError("請填寫本機 SSH 設定中的主機別名。")
    url = normalize_site(network)
    main = normalize_domain(urlsplit(url).hostname)
    if url != "https://" + main:
        raise ValueError("請填寫 WordPress 網路主站的 HTTPS 根網址。")
    return {"alias": alias, "network": url}


def run(cfg, action, *, domain="", title="", key=""):
    target = settings(cfg["alias"], cfg["network"])
    if action not in ("check", "route", "create"):
        raise ValueError(_BAD)
    payload = dict(action=action, network=target["network"], domain=domain, title=title, key=key)
    cmd = ["/usr/bin/ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
           "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes",
           "-o", "PermitLocalCommand=no", "-o", "ConnectTimeout=12", "-o", "ControlPath=none",
           target["alias"], _COMMAND]
    try:
        result = subprocess.run(cmd, input=json.dumps(payload).encode()+b"\n",
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=240 if action == "route" else 90, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError("VPS 作業逾時。請先核對進度，再用原任務重試。") from None
    except OSError:
        raise ValueError("無法啟動本機 SSH。") from None
    if result.returncode == 255 or not result.stdout:
        raise ValueError("無法連接 VPS。請確認 SSH 別名、主機指紋、專用金鑰與伺服器工具。")
    try:
        if len(result.stdout) > 8192:
            raise ValueError
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError(_BAD) from None
    if data.get("ok") is False:
        # 只接收主機處理器明定的安全使用者提示，絕不轉送 stderr 或原始輸出。
        hint = data.get("error")
        if (set(data) == {"ok", "error"} and isinstance(hint, str) and hint.isprintable()
                and 0 < len(hint) <= 200 and not (key and key in hint)):
            raise ValueError(hint)
        raise ValueError(_BAD)
    if (result.returncode or data.get("ok") is not True or data.get("network") != target["network"]
            or data.get("domain") != domain or data.get("server") not in ("nginx", "caddy")):
        raise ValueError(_BAD)
    ip = validate_ip(data.get("ip"))
    if cfg.get("ip", ip) != ip or cfg.get("server", data["server"]) != data["server"]:
        raise ValueError("主機 IP 或 Web 伺服器已變更，請重新驗證連線。")
    info = dict(ip=ip, server=data["server"])
    if action == "create":
        for name in ("username", "password"):
            value = data.get(name)
            if not isinstance(value, str) or not value.strip() or len(value) > 256 or not value.isprintable():
                raise ValueError(_BAD)
            info[name] = value
    return info


def resolves(domain, ip):
    try:
        addresses = socket.getaddrinfo(normalize_domain(domain), 443, type=socket.SOCK_STREAM)
        return {a[4][0] for a in addresses} == {validate_ip(ip)}
    except OSError:
        return False


def proves_route(domain, ip, key):
    """驗證公開憑證並比對本次任務的識別碼。固定 IP，保留原網域的 SNI 與憑證驗證。"""
    target = validate_ip(ip)
    conn = http.client.HTTPSConnection(normalize_domain(domain), port=443, timeout=8)
    conn._create_connection = lambda addr, timeout, source_address=None: socket.create_connection(
        (target, 443), timeout=timeout, source_address=source_address)
    try:
        conn.request("GET", "/.well-known/serpwatch-site", headers={"User-Agent":"SerpWatch/1.0"})
        with conn.getresponse() as response:
            return response.status == 200 and response.read(128).strip() == hashlib.sha256(key.encode()).hexdigest().encode()
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()
