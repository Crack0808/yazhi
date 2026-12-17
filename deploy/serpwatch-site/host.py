"""Linux 固定 SSH 指令。以 WordPress 屬主執行，僅接受一行 JSON。"""
import fcntl
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
PROC = Path("/proc")
MAX_LINE = 8192
INVALID = "建站請求格式不正確，請核對站址、名稱與任務編號。"
BAD_CONFIG = "請確認伺服器上的 config.json、程式位置及目錄權限。"
CONFLICT = "此網域已有不同的站點設定，請先由管理員核對。"


class HostError(Exception):
    """只有本機產生且不含操作資料的提示可回傳給工作台。"""


def _object(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError
    return dict(pairs)


def _decode(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    if not isinstance(obj, dict):
        raise ValueError
    return obj


def _domain(name):
    labels = name.split(".")
    if (len(name) > 253 or len(labels) < 2
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels)
            or not (re.fullmatch(r"[a-z]{2,63}", labels[-1]) or labels[-1].startswith("xn--"))):
        return False
    try:
        name.encode("ascii").decode("idna")
    except UnicodeError:
        return False
    return True


def _request(raw):
    try:
        if len(raw) > MAX_LINE:
            raise ValueError
        req = _decode(raw)
        if set(req) != {"action", "network", "domain", "key", "title"} or not all(
                isinstance(value, str) for value in req.values()):
            raise ValueError
        action, network, domain, key, title = (req[k] for k in ("action", "network", "domain", "key", "title"))
        if (action not in ("check", "route", "create") or not network.startswith("https://")
                or not _domain(network[8:]) or not title.isprintable() or len(title) > 200):
            raise ValueError
        if action == "check" and not domain and not key:
            return req
        if not _domain(domain) or not title.strip() or not re.fullmatch("[0-9a-f]{32}", key):
            raise ValueError
        if domain == network[8:]:
            raise HostError("不能把 WordPress 主站網域當作新站。")
        return req
    except (ValueError, RecursionError):
        raise HostError(INVALID) from None


def _path(cfg, key, directory=False, executable=False):
    value = cfg.get(key)
    if not isinstance(value, str) or not value.isprintable() or not value.startswith("/"):
        raise HostError(BAD_CONFIG)
    path = Path(value)
    if (".." in path.parts or not (path.is_dir() if directory else path.is_file())
            or (executable and not os.access(path, os.X_OK))):
        raise HostError(BAD_CONFIG)
    return path


def _server(cfg):
    selected = cfg.get("server", "auto")
    if selected in ("caddy", "nginx"):
        return selected
    if selected != "auto":
        raise HostError("server 僅支援 auto、nginx 或 caddy。")
    observed = set()
    names = {"nginx": "nginx", "caddy": "caddy", "apache2": "Apache", "httpd": "Apache"}
    for comm in PROC.glob("[0-9]*/comm"):
        try:
            process = comm.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            continue
        if process in names:
            observed.add(names[process])
    if observed == {"nginx"} or observed == {"caddy"}:
        return observed.pop()
    if observed == {"Apache"}:
        raise HostError("僅偵測到 Apache，目前不支援自動設定 Apache。")
    found = "偵測到 " + "、".join(sorted(observed)) if observed else "未偵測到 nginx、caddy 或 Apache"
    raise HostError(found + "，請核對實際服務並在 config.json 手動指定 server。")


def _ip(value):
    error = "請在 config.json 的 public_ip 設定 VPS 的公用 IPv4 位址。"
    if not isinstance(value, str):
        raise HostError(error)
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        raise HostError(error) from None
    if (value != str(ip) or not ip.is_global or ip.is_multicast or ip.is_reserved
            or value.startswith(("192.0.0.", "192.88.99."))):
        raise HostError(error)
    return value


def _run(argv, cwd, error, payload=None):
    # 不繼承 SSH_ORIGINAL_COMMAND、使用者傳入的環境變數或任何命令列參數。
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": pwd.getpwuid(os.geteuid()).pw_dir,
           "LANG": "C.UTF-8", "WP_CLI_DISABLE_AUTO_CHECK_UPDATE": "1"}
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, input=payload if payload is not None else b"",
                              stdout=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=55 if payload is not None else 20)
    except (OSError, subprocess.SubprocessError):
        raise HostError(error) from None
    if done.returncode:
        raise HostError(error)
    return done.stdout


def _wordpress(cfg, req):
    cli = _path(cfg, "wp_cli", executable=True)
    root = _path(cfg, "wp_path", directory=True)
    php = ROOT / "wordpress.php"
    if not php.is_file():
        raise HostError(BAD_CONFIG)
    command = [str(cli), "--path=" + str(root), "--url=" + cfg["network"], "--no-color", "eval-file", str(php)]
    payload = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
    raw = _run(command, ROOT, "無法執行 WP-CLI，請檢查多站點設定、路徑與權限。", payload)
    try:
        if len(raw) > MAX_LINE:
            raise ValueError
        result = _decode(raw)
        if result.get("ok") is False:
            message = result.get("error")
            if isinstance(message, str) and 0 < len(message) <= 200 and message.isprintable():
                raise HostError(message)
            raise ValueError
        if (result.get("ok") is not True or result.get("network") != cfg["network"]
                or result.get("domain") != req["domain"]):
            raise ValueError
        if req["action"] == "check":
            return {}
        user, password = result.get("username"), result.get("password")
        if (not all(isinstance(s, str) and s.strip() and s.isprintable() for s in (user, password))
                or ":" in user or len(user) > 150 or len(password) > 256):
            raise ValueError
        return {"username": user, "password": password}
    except (ValueError, RecursionError):
        raise HostError("無法核對 WordPress 回覆，請確認主站及子站狀態。") from None


def _snippet(domain, key):
    digest = hashlib.sha256(key.encode("ascii")).hexdigest()
    return (f'{domain} {{\n'
            '    handle /.well-known/serpwatch-site {\n'
            f'        respond "{digest}" 200\n'
            '    }\n'
            '    handle {\n'
            '        import sw-multisite\n'
            '    }\n'
            '}\n').encode("ascii")


def _present(path, content):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_size != len(content) or path.read_bytes() != content:
        raise HostError(CONFLICT)
    return True


def _caddy(cfg, action, domain, key):
    caddy = _path(cfg, "caddy", executable=True)
    main = _path(cfg, "caddyfile")
    folder = Path(cfg["sites_dir"])
    lines = [s.partition("#")[0].strip().split() for s in main.read_text(encoding="utf-8").splitlines()]
    if (["(sw-multisite)", "{"] not in lines
            or ["import", str(folder / "*.caddy")] not in lines):
        raise HostError("請在 Caddyfile 定義 (sw-multisite) 並匯入站點目錄的 *.caddy。")

    def apply(command):
        message = "Caddy 設定驗證失敗。" if command == "validate" else "Caddy 重新載入失敗，請確認管理介面及權限。"
        _run([str(caddy), command, "--config", str(main), "--adapter", "caddyfile"], main.parent, message)

    if domain:
        # 單一檔名在 Linux 最長 255 位元組。
        stem = domain if len(domain) <= 249 else hashlib.sha256(domain.encode("ascii")).hexdigest()
        path = folder / (stem + ".caddy")
        content = _snippet(domain, key)
        exists = _present(path, content)
    if action == "check":
        with tempfile.TemporaryFile(dir=folder):
            pass
        apply("validate")
        return
    if action == "create":
        if not exists:
            raise HostError("此網域尚未建立 Caddy 路由，請先完成站址設定。")
        return

    # 臨時檔不符合 *.caddy。使用硬連結一次公開完整內容，絕不覆寫已存在的檔案。
    created = None
    try:
        if not exists:
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".sw-") as tmp:
                tmp.write(content)
                tmp.flush()
                os.fchmod(tmp.fileno(), 0o644)
                os.fsync(tmp.fileno())
                try:
                    os.link(tmp.name, path)
                except FileExistsError:
                    raise HostError(CONFLICT) from None
                created = os.fstat(tmp.fileno())
        apply("validate")
        apply("reload")
    except Exception:
        # 只移除本次新增且未被替換的片段。舊設定即使重載失敗也要保留。
        if created and os.path.samestat(created, path.lstat()):
            path.unlink()
        raise


def _web(cfg, action, domain, key):
    if cfg["server"] == "caddy":
        return _caddy(cfg, action, domain, key)
    # python -I 不會將腳本目錄加入 sys.path，只由固定的本機路徑載入介面。
    spec = importlib.util.spec_from_file_location("nginx_adapter", ROOT / "nginx_adapter.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        module.web(cfg, action, domain, key)
    except ValueError as exc:
        raise HostError(str(exc)) from None


def _dispatch(req, cfg):
    if cfg.get("network") != req["network"]:
        raise HostError("請求的 WordPress 主站與伺服器設定不符。")
    ip = _ip(cfg.get("public_ip"))
    action, domain = req["action"], req["domain"]
    if action == "check":
        _wordpress(cfg, req)
    cfg["server"] = _server(cfg)
    folder = _path(cfg, "sites_dir", directory=True)
    fd = os.open(folder / ".serpwatch.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _web(cfg, action, domain, req["key"])
        credentials = _wordpress(cfg, req) if action == "create" else {}
    return dict(ok=True, server=cfg["server"], ip=ip, network=cfg["network"], domain=domain, **credentials)


def handle(raw):
    try:
        req = _request(raw)
        cfg = _decode((ROOT / "config.json").read_bytes())
        return _dispatch(req, cfg)
    except HostError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:
        return {"ok": False, "error": BAD_CONFIG}


if __name__ == "__main__":
    response = handle(sys.stdin.buffer.readline(MAX_LINE + 1))
    print(json.dumps(response, ensure_ascii=True, separators=(",", ":")))
