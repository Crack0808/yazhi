"""只讀取部署所需的本機狀態。以 WordPress 檔案擁有者執行。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def main():
    folder = Path(__file__).resolve().parent
    config = folder / "config.json"
    if not Path("/proc").is_dir():
        raise SystemExit("請在 Linux VPS 上執行。")
    names = set()
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            name = comm.read_text().strip()
        except (OSError, UnicodeError):
            continue
        if name in ("nginx", "caddy", "apache2", "httpd"):
            names.add(name)
    print("Web 伺服器", "、".join(sorted(names)) or "未偵測到")
    if not names or len(names) > 1 or names & {"apache2","httpd"}:
        print("請核對 80 和 443 實際由誰處理。支援 Nginx 或 Caddy。")
    for program in ("wp","php","nginx","certbot","caddy"):
        print(program, shutil.which(program) or "未在 PATH 找到")
    print("PHP-FPM", " ".join(str(p) for p in Path("/run/php").glob("*.sock")) or "請核對主站設定")
    if not config.exists():
        print("請先依 README.md 設定 config.json，再重新執行以驗證完整環境。")
        return
    if os.geteuid() == 0:
        raise SystemExit("請使用 WordPress 檔案擁有者驗證，不能用 root。")
    cfg = json.loads(config.read_text())
    req = dict(action="check",network=cfg["network"],domain="",title="",key="")
    checked = subprocess.run(["/usr/bin/python3","-I",str(folder/"host.py")],
                             input=(json.dumps(req)+"\n").encode("ascii"),timeout=90,stdout=subprocess.PIPE)
    if checked.returncode:
        raise SystemExit("主機檢查未完成。")
    result = json.loads(checked.stdout)
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result.get("ok") is True else 1)


if __name__ == "__main__":
    main()
