"""Ubuntu Nginx 適配器。非特權端只傳任務資料，特權端只執行固定的建站流程。"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile


APP = Path("/opt/serpwatch-site")
SCRIPT = APP / "nginx_adapter.py"
NGINX = Path("/usr/sbin/nginx")
CERTBOT = Path("/usr/bin/certbot")
WEBROOT_PLUGIN = Path("/usr/lib/python3/dist-packages/certbot/_internal/plugins/webroot.py")
MAIN = Path("/etc/nginx/nginx.conf")
SITES = Path("/etc/nginx/conf.d")
SNIPPET = Path("/etc/nginx/snippets/serpwatch-multisite.conf")
ACME = Path("/var/www/serpwatch-acme")
LE = Path("/etc/letsencrypt")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "HOME": "/root"}
MESSAGES = {
    "invalid": "Nginx 建站請求格式不正確。",
    "access": "無法執行 Nginx 建站程式，請確認 sudo 權限和安裝路徑。",
    "unsafe": "請核對 Nginx 站點目錄、設定片段和建站程式的擁有者及權限。",
    "conflict": "此網域已有其他站點設定或設定曾被修改，請由管理員核對。",
    "nginx": "Nginx 設定檢查或重新載入失敗，請確認服務、主設定與站點匯入路徑。",
    "account": "請確認已安裝 Certbot、建立正式帳戶並設定 ACME 網頁根目錄。",
    "cert": "無法取得 HTTPS 憑證，請確認網域解析、連接埠 80 和 Certbot 紀錄。",
    "missing": "尚未找到此任務的 HTTPS 設定，請先完成站址設定。",
    "rollback": "未能確認 Nginx 設定已回復，請由管理員核對後再操作。",
}


def _validate(action, domain, key):
    if not all(isinstance(value, str) for value in (action, domain, key)):
        raise ValueError("invalid")
    if action == "check" and domain == key == "":
        return
    labels = domain.split(".")
    if (action not in ("check", "route", "create") or not re.fullmatch("[0-9a-f]{32}", key)
            or len(domain) > 240 or len(labels) < 2
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels)
            or not (re.fullmatch("[a-z]{2,63}", labels[-1]) or labels[-1].startswith("xn--"))):
        raise ValueError("invalid")
    try:
        domain.encode("ascii").decode("idna")
    except UnicodeError:
        raise ValueError("invalid") from None


def web(config: dict, action: str, domain: str, key: str) -> None:
    """host.py 使用的介面。設定檔中的路徑及命令均不會傳給 sudo。"""
    try:
        _validate(action, domain, key)
    except ValueError:
        raise ValueError(MESSAGES["invalid"]) from None
    payload = json.dumps({"action": action, "domain": domain, "key": key}) + "\n"
    try:
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", "/usr/bin/python3", "-I", str(SCRIPT)],
            cwd="/", env={"PATH": ENV["PATH"], "LANG": ENV["LANG"]}, input=payload.encode("ascii"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=205 if action == "route" else 19,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError(MESSAGES["access"]) from None
    code = result.stdout.strip().decode("ascii", "replace")
    if result.returncode != 0 or code != "ok":
        raise ValueError(MESSAGES.get(code, MESSAGES["access"]))


def _trusted(path, directory=False):
    """逐層核對固定路徑，拒絕連結與可由非 root 帳戶改寫的檔案或目錄。"""
    for part in (path, *path.parents):
        info = part.lstat()
        is_dir = directory or part != path
        if (info.st_uid != 0 or info.st_mode & 0o022 or
                not (stat.S_ISDIR(info.st_mode) if is_dir else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
            raise ValueError("unsafe")


def _environment(domain, action):
    for path in (SCRIPT, APP / "config.json", MAIN, SNIPPET, NGINX):
        _trusted(path)
    _trusted(SITES, directory=True)
    network = json.loads((APP / "config.json").read_text(encoding="utf-8")).get("network")
    if not isinstance(network, str) or not network.startswith("https://"):
        raise ValueError("unsafe")
    if domain and network.rstrip("/").lower() == "https://" + domain:
        raise ValueError("conflict")
    if action == "create":
        return
    try:
        _trusted(CERTBOT)
        _trusted(WEBROOT_PLUGIN)
        if not os.access(CERTBOT, os.X_OK):
            raise ValueError
        _trusted(ACME, directory=True)
        for path in (ACME / ".well-known", ACME / ".well-known/acme-challenge"):
            if os.path.lexists(path):
                _trusted(path, directory=True)
        accounts = LE / "accounts/acme-v02.api.letsencrypt.org/directory"
        _trusted(accounts, directory=True)
        candidates = [item for item in accounts.iterdir() if re.fullmatch("[0-9a-f]{32}", item.name)]
        if len(candidates) != 1:
            raise ValueError
        for name in ("regr.json", "private_key.json"):
            _trusted(candidates[0] / name)
    except (OSError, ValueError):
        raise ValueError("account") from None


def _run(argv, error="nginx", timeout=6):
    try:
        result = subprocess.run(argv, cwd="/", env=ENV, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise ValueError(error) from None
    if result.returncode or b"conflicting server name" in result.stderr.lower():
        raise ValueError(error)
    return result.stdout


def _directives(text):
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";{}")
    lexer.whitespace_split = True
    words = []
    for token in lexer:
        if re.fullmatch(r"[;{}]+", token):
            if token.startswith(";") and words:
                yield words
            words = []
        else:
            words.append(token)


def _overlaps(name, domain):
    name = name.lower().rstrip(".")
    # 正規表示式或動態名稱無法在 Python 中可靠模擬 Nginx 的比對，交由管理員確認。
    return (name.startswith("~") or "$" in name or name == domain
            or (name.startswith(".") and (name[1:] == domain or domain.endswith(name)))
            or (name.startswith("*.") and domain.endswith(name[1:]))
            or (name.endswith(".*") and domain.startswith(name[:-1])))


def _preflight(domain, path, present):
    dump = _run([str(NGINX), "-T"]).decode("utf-8", "replace")
    parts = re.split(r"(?m)^# configuration file (.+):\n", dump)
    imported = loaded = False
    for source, text in zip(parts[1::2], parts[2::2]):
        # Ubuntu 的 sites-enabled 常用 root 建立的連結，仍要核對來源目錄和實際檔案。
        file = Path(source)
        if not file.is_absolute():
            raise ValueError("unsafe")
        _trusted(file.parent, directory=True)
        _trusted(file.resolve(strict=True))
        if source == str(path):
            loaded = True
            continue
        for directive in _directives(text):
            if source == str(MAIN) and directive == ["include", str(SITES / "*.conf")]:
                imported = True
            if domain and directive[0] == "server_name" and any(_overlaps(n, domain) for n in directive[1:]):
                raise ValueError("conflict")
    if not imported or loaded != present:
        raise ValueError("nginx")


def _templates(domain, key):
    digest = hashlib.sha256(key.encode("ascii")).hexdigest()
    lineage = "serpwatch-" + hashlib.sha256((domain + ":" + key).encode("ascii")).hexdigest()
    live = LE / "live" / lineage
    http = (f"# serpwatch {digest}\nserver {{\n    listen 80;\n    server_name {domain};\n"
            "    location ^~ /.well-known/acme-challenge/ {\n"
            f"        root {ACME};\n        default_type text/plain;\n        try_files $uri =404;\n    }}\n")
    temporary = http + "    location / { return 404; }\n}\n"
    final = (http + f"    location / {{ return 301 https://{domain}$request_uri; }}\n}}\n"
             f"server {{\n    listen 443 ssl;\n    server_name {domain};\n"
             f"    ssl_certificate {live}/fullchain.pem;\n    ssl_certificate_key {live}/privkey.pem;\n"
             "    location = /.well-known/serpwatch-site {\n        default_type text/plain;\n"
             f'        return 200 "{digest}";\n    }}\n    include {SNIPPET};\n}}\n')
    return temporary.encode("ascii"), final.encode("ascii"), lineage


def _read(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    _trusted(path)
    if info.st_size > 8192:
        raise ValueError("conflict")
    return path.read_bytes()


def _lineage(name, required=False):
    """檢查 Certbot 管理的憑證目錄與連結，禁止改用他站憑證或自訂檔案。"""
    live, archive = LE / "live" / name, LE / "archive" / name
    renewal = LE / "renewal" / (name + ".conf")
    for path in (live.parent, archive.parent, renewal.parent):
        if os.path.lexists(path):
            _trusted(path, directory=True)
    if not required and not any(os.path.lexists(path) for path in (live, archive, renewal)):
        return
    try:
        _trusted(renewal)
        _trusted(live, directory=True)
        _trusted(archive, directory=True)
        for part in ("fullchain", "privkey"):
            file = (live / (part + ".pem")).resolve(strict=True)
            if file.parent != archive or not re.fullmatch(part + r"[0-9]+\.pem", file.name):
                raise ValueError("cert")
            _trusted(file)
    except (OSError, RuntimeError):
        raise ValueError("cert") from None


def _publish(path, old, new):
    """首次新增用硬連結避免覆寫。只在檔案仍與預期完全相同時替換或回復。"""
    if new is None:
        if _read(path) != old:
            raise ValueError("conflict")
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=SITES, prefix=".serpwatch-", delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(new)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.fsync(tmp.fileno())
            if old is None:
                os.link(staged, path)
            elif _read(path) == old:
                os.replace(staged, path)
            else:
                raise ValueError("conflict")
        finally:
            staged.unlink(missing_ok=True)


def _reload():
    _run([str(NGINX), "-t"])
    _run([str(NGINX), "-s", "reload"])


def _route(domain, path, initial, http, tls, lineage):
    current = initial
    try:
        if current is None:
            _publish(path, None, http)
            current = http
        _reload()
        if current == tls:
            return
        _run([str(CERTBOT), "certonly", "--config", "/dev/null", "--non-interactive", "--webroot",
              "--webroot-path", str(ACME), "--cert-name", lineage, "--domains", domain,
              "--keep-until-expiring", "--no-directory-hooks"], "cert", timeout=140)
        _lineage(lineage, required=True)
        _publish(path, current, tls)
        current = tls
        _reload()
    except Exception:
        if current != initial:
            try:
                _publish(path, current, initial)
                _reload()
            except Exception:
                raise ValueError("rollback") from None
        raise


def _operate(action, domain, key):
    _validate(action, domain, key)
    _environment(domain, action)
    # 特權端另鎖定 root 管理的目錄，不仰賴呼叫者的鎖定狀態。
    fd = os.open(SITES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not domain:
            _preflight("", None, False)
            return
        path = SITES / f"serpwatch-{domain}.conf"
        http, tls, lineage = _templates(domain, key)
        initial = _read(path)
        if initial not in (None, http, tls):
            raise ValueError("conflict")
        _lineage(lineage, required=initial == tls)
        _preflight(domain, path, initial is not None)
        if action == "create" and initial != tls:
            raise ValueError("missing")
        if action == "route":
            _route(domain, path, initial, http, tls, lineage)
    finally:
        os.close(fd)


def _request(raw):
    if not raw or len(raw) > 1024:
        raise ValueError("invalid")
    try:
        fields = json.loads(raw.decode("ascii"), object_pairs_hook=list)
        if not isinstance(fields, list) or len(fields) != 3 or not all(isinstance(p, tuple) for p in fields):
            raise ValueError
        request = dict(fields)
        if set(request) != {"action", "domain", "key"}:
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError("invalid") from None
    _operate(**request)


def _main():
    try:
        if os.geteuid() != 0 or not sys.flags.isolated or sys.argv != [str(SCRIPT)]:
            return "access"
        _request(sys.stdin.buffer.read(1025))
        return "ok"
    except ValueError as error:
        return str(error) if str(error) in MESSAGES else "unsafe"
    except Exception:
        return "unsafe"


if __name__ == "__main__":
    message = _main()
    print(message)
    sys.exit(0 if message == "ok" else 1)
