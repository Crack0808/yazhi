"""獨立的本機 Chrome 工作階段。僅傳送該次操作需要的公開欄位。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from threading import Timer
from .publication_tags import valid_tag
from .media_platforms import BROWSER_PLATFORMS, REQUIRES_PERMISSION, browser_permitted, valid_identity, browser_receipt

WORKER = Path(__file__).resolve().parent / "browser" / "worker.cjs"
UNCONFIRMED = "尚未確認是否上線。請先至原站檢查發布紀錄，再回來核對結果。"


class NotStarted(ValueError):
    """確認沒有啟動瀏覽器工作時，允許安全重試。"""


class Session:
    """僅用於登入，發布工作不接收人工操作。"""
    def __init__(self, stream):
        self.stream = stream
        self.confirmed = False

    def finish(self):
        if not self.confirmed:
            try:
                self.stream.write("finish\n")
                self.stream.flush()
                self.confirmed = True
            except (OSError, ValueError):
                pass  # 工作階段已經關閉，以它的最後回覆為準。


def run(root: Path, account: dict, article: dict | None = None, progress=lambda message: None) -> dict:
    node = shutil.which("node")
    if not node or not WORKER.is_file():
        raise NotStarted("請先安裝 Node.js 20 以上版本與 Google Chrome，並在專案執行 npm ci。")
    if not re.fullmatch("[0-9a-f]{32}", account["profile"]):
        raise NotStarted("無效的帳號資料夾。")
    platform = account["platform"]
    if platform not in BROWSER_PLATFORMS or account["mode"] != "browser":
        raise NotStarted("不支援的媒體帳號。")
    if account["identity"] and not valid_identity(platform, account["identity"]):
        raise NotStarted("媒體帳號身分與平台不符。")
    if platform in REQUIRES_PERMISSION and (not account.get("channel_rev") or not browser_permitted(account)):
        raise NotStarted("尚未確認平台自動化許可。")
    login = article is None
    if not login:
        if (BROWSER_PLATFORMS[platform]["capability"] != "auto" or account.get("state") != "connected"
                or account.get("manual") or not account["identity"]):
            raise NotStarted("請先驗證支援瀏覽器發布的帳號。")
        if (article.get("operation") != "create" or article.get("target_url")
                or article.get("video_path") or article.get("media_url")
                or article.get("platform", platform) != platform):
            raise NotStarted("背景發文僅支援在已選平台新增文章。")
        if any(not isinstance(article.get(k), str) or not article[k].strip() for k in ("title", "content")):
            raise NotStarted("請填寫標題與內文。")
    path = root / account["profile"]
    try:
        for folder in (root, path):
            if folder.is_symlink():
                raise NotStarted("帳號資料夾不得為符號連結。")
            folder.mkdir(mode=0o700, exist_ok=True)
            folder.chmod(0o700)
    except OSError:
        raise NotStarted("無法開啟帳號目錄。") from None
    job = dict(action="login" if login else "publish", profile=str(path.resolve()), platform=platform,
               alias=account["alias"], manual=bool(account.get("manual")) if not login else False,
               identity=account["identity"], salon=account["salon"], category=account["category"])
    if platform in REQUIRES_PERMISSION:
        job["permitted"] = browser_permitted(account)
    if not login:
        if platform == "instagram":
            image = article.get("image_path")
            if (not isinstance(image, Path) or not image.is_absolute() or image.is_symlink() or not image.is_file()
                    or image.suffix not in (".jpg", ".jpeg") or not 0 < image.stat().st_size <= 8 * 1024**2):
                raise NotStarted("請選擇本機 JPEG 圖片。")
            job["image_path"] = str(image)
        elif article.get("image_path"):
            raise NotStarted("此平台不接受圖片。")
        job.update(headline=article["title"], content=article["content"], operation="create")
        if article.get("tag"):
            if platform != "vocus" or not valid_tag(article["tag"]):
                raise NotStarted("此平台無法使用這個文章標籤，未送出。")
            job["tag"] = article["tag"]
    env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR", "USER", "LOGNAME", "LANG", "DISPLAY",
                                      "XAUTHORITY", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY") if k in os.environ}
    result = {}
    try:
        process = subprocess.Popen([node, str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, encoding="utf-8", env=env)
    except OSError:
        raise NotStarted("無法啟動本機瀏覽器元件。") from None
    with process as child:
        timer = Timer(660 if login else 120, child.kill)
        timer.daemon = True
        timer.start()
        session = Session(child.stdin) if login else None
        try:
            child.stdin.write(json.dumps(job, ensure_ascii=False) + "\n")
            child.stdin.flush()
            for line in child.stdout:
                if len(line) > 4096:
                    continue
                event = json.loads(line)
                if not isinstance(event, dict):
                    continue
                if (event.get("ready") and session and not BROWSER_PLATFORMS[platform].get("verified_login")
                        and not account["identity"]):
                    progress(session)
                elif "progress" in event:
                    progress(str(event["progress"])[:350])
                elif "state" in event:
                    result = event
                    if session:
                        result["confirmed"] = session.confirmed
        finally:
            timer.cancel()
            if child.poll() is None:
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
    if not login:
        if result.get("state") == "published":
            url = browser_receipt(platform, result.get("url", ""), account["identity"])
            if url:
                return dict(result, url=url)
        if result.get("state") not in ("failed", "pending"):
            return {"state": "pending", "url": "", "message": UNCONFIRMED}
    return result
