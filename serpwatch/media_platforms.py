"""工作台與 Chrome 共用平台目錄。只接受所選平台的正式身分及公開網址。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from .publish_transport import valid_result_url

BROWSER_PLATFORMS = json.loads(
    (Path(__file__).parent / "browser" / "platforms.json").read_text(encoding="utf-8")
)

# 舊版的網站登入不能當作使用者確認過的自動化許可。
BROWSER_PERMISSION = "browser-permission-v1"
REQUIRES_PERMISSION = frozenset(k for k, meta in BROWSER_PLATFORMS.items() if meta.get("permission"))


def browser_permitted(account):
    return account["platform"] not in REQUIRES_PERMISSION or account["channel_rev"] == BROWSER_PERMISSION


_PROFILES = {
    "vocus": r"vocus\.cc/user/[A-Za-z0-9_-]+",
    "pixnet": r"[a-z0-9-]+\.pixnet\.net/blog",
    "medium": r"medium\.com/@[A-Za-z0-9_.-]+",
    "youtube": r"www\.youtube\.com/(?:@[\w.%-]+|channel/UC[\w-]+)",
    "x": r"x\.com/[A-Za-z0-9_]{1,15}",
    "threads": r"www\.threads\.com/@[A-Za-z0-9_.]+",
    "instagram": r"www\.instagram\.com/[A-Za-z0-9_.]+",
    "facebook": r"www\.facebook\.com/(?:[A-Za-z0-9.]+|profile\.php\?id=[0-9]+)",
    "linkedin": r"www\.linkedin\.com/in/[\w.%-]+/",
    "github": r"github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}",
    "wikipedia": r"zh\.wikipedia\.org/wiki/User:[^/?#]+",
}
_RESERVED = set(("account accounts create direct explore features feed friends groups home i login logout "
                 "marketplace me messages notifications organizations orgs pages profile reel reels search "
                 "sessions settings stories users watch signup pricing security topics enterprise").split())


def valid_identity(platform, url):
    pattern = _PROFILES.get(platform)
    if not pattern or not valid_result_url(url) or not re.fullmatch("https://" + pattern, url):
        return False
    parsed = urlsplit(url)
    if platform in ("github", "x", "instagram", "facebook") and parsed.path[1:].lower() in _RESERVED:
        return False
    if platform == "pixnet" and parsed.hostname.split(".")[0] in ("www", "panel", "login", "member", "accounts", "api"):
        return False
    return _clean_path(parsed.path)


def _clean_path(path):
    decoded = unquote(path)
    return not (any(p in (".", "..") for p in decoded.split("/"))
                or re.search(r"[\x00-\x1f\x7f\\?#]", decoded) or decoded.count("/") != path.count("/"))


def browser_destination(platform):
    site = BROWSER_PLATFORMS[platform]
    return "Chrome · " + urlsplit(site["home"]).hostname.removeprefix("www.")


def assisted(account, update=False):
    return bool(account and account["mode"] == "browser" and (
        update or account.get("manual") or BROWSER_PLATFORMS[account["platform"]]["capability"] != "auto"))


def public_url(platform, url, identity=""):
    """移除追蹤參數，避免把登入、設定頁、其他平台或含有授權碼的網址寫入監控。"""
    if not valid_result_url(url) or len(url) > 4096:
        return ""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.port is not None or not _clean_path(parsed.path):
        return ""
    host = parsed.hostname
    path = parsed.path.rstrip("/")
    params = parse_qs(parsed.query)
    base = "https://" + host + path
    name = identity.rstrip("/").split("/")[-1] if identity else ""
    owner = urlsplit(identity).hostname if identity else ""
    def query(keys, patterns):
        if all(len(params.get(key, [])) == 1 and re.fullmatch(pattern, params[key][0])
               for key, pattern in zip(keys, patterns)):
            return base + "?" + urlencode({key: params[key][0] for key in keys})
        return ""

    if platform == "vocus":
        if host == "vocus.cc" and re.fullmatch(r"/article/[0-9a-f]{24}", path):
            return base
    elif platform == "pixnet":
        if (re.fullmatch(r"[a-z0-9-]+\.pixnet\.net", host) and (not owner or host == owner)
                and re.fullmatch(r"/blog/(?:posts|post)/[0-9]+(?:-[^/]+)?", path)):
            return base
    elif platform == "medium":
        slug = r"/(?:[^/]+-)?[0-9a-f]{12}"
        if host == "medium.com":
            match = re.fullmatch(r"/(@?[\w.-]+)" + slug, path)
            if match and (not name or not match[1].startswith("@") or match[1].lower() == name.lower()):
                return base
        if re.fullmatch(r"[\w-]+\.medium\.com", host) and re.fullmatch(slug, path):
            if not name or host == name.lstrip("@").lower() + ".medium.com":
                return base
    elif platform == "104":
        if host in ("www.104.com.tw", "104.com.tw") and re.fullmatch(r"/(?:company|job)/[A-Za-z0-9_-]+", path):
            return base
    elif platform == "youtube":
        if host == "youtu.be" and re.fullmatch(r"/[\w-]{11}", path):
            return "https://www.youtube.com/watch?v=" + path[1:]
        if host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
            if path == "/watch":
                return query(["v"], [r"[\w-]{11}"])
            if re.fullmatch(r"/(?:post/[\w-]+|(?:shorts|live)/[\w-]{11}|channel/UC[\w-]+|@[\w.%-]+)", path):
                return base
    elif platform == "facebook" and host in ("facebook.com", "www.facebook.com", "m.facebook.com"):
        if identity:
            if host != "www.facebook.com":
                return ""
            if path in ("/permalink.php", "/story.php"):
                if "profile.php?id=" not in identity or params.get("id") != [identity.split("=")[-1]]:
                    return ""
            elif not re.fullmatch("/" + re.escape(name) + r"/posts/[\w-]+", path):
                return ""
        if path in ("/permalink.php", "/story.php"):
            return query(["story_fbid", "id"], [r"[A-Za-z0-9]+", r"\d+"])
        if path == "/watch":
            return query(["v"], [r"\d+"])
        if re.fullmatch(r"/(?:[\w.]+/(?:posts|videos)/[\w-]+|reel/\d+|share/(?:p|r|v)/[\w-]+)", path):
            return base
    elif platform == "instagram" and host in ("instagram.com", "www.instagram.com"):
        if identity and not path.startswith("/p/"):
            return ""
        if re.fullmatch(r"/(?:p|reel|tv)/[A-Za-z0-9_-]+", path):
            return base + "/"
    elif platform == "threads" and host in ("threads.com", "www.threads.com", "threads.net", "www.threads.net"):
        match = re.fullmatch(r"/(@[\w.]+)/post/[\w-]+", path)
        if match and (not name or match[1].lower() == name.lower()):
            return base
    elif platform == "x" and host in ("x.com", "www.x.com", "twitter.com"):
        match = re.fullmatch(r"/([A-Za-z0-9_]{1,15})/status/[0-9]+", path)
        if match and (not name or match[1].lower() == name.lower()):
            return "https://x.com" + path
    elif platform == "linkedin" and host in ("linkedin.com", "www.linkedin.com"):
        if re.fullmatch(r"/(?:feed/update/urn:li:(?:activity|share|ugcPost):\d+|posts/[^/]+)", path):
            return base + "/"
    elif platform == "github":
        match = re.fullmatch(r"/([\w-]+)/[a-f0-9]{20,40}", path)
        if host == "gist.github.com" and match and (not name or match[1].lower() == name.lower()):
            return base
        if not identity and host == "github.com" and re.fullmatch(r"/[\w-]+/[\w.-]+(?:/(?:blob|releases|discussions)/.+)?", path):
            if path.split("/")[1].lower() not in _RESERVED:
                return base
    elif platform == "podcast" and host == "open.spotify.com":
        if re.fullmatch(r"/(?:intl-[a-z-]+/)?(?:episode|show)/[A-Za-z0-9]+", path):
            return base
    elif platform == "press" and host in ("prnewswire.com", "www.prnewswire.com", "en.prnasia.com", "tw.prnasia.com"):
        if re.fullmatch(r"/(?:news-releases|releases)/.+\.s?html", path):
            return base
    elif platform == "crunchbase" and host in ("www.crunchbase.com", "crunchbase.com"):
        if re.fullmatch(r"/organization/[\w-]+", path):
            return base
    elif platform == "wikipedia" and re.fullmatch(r"[a-z-]+\.wikipedia\.org", host):
        if re.fullmatch(r"/(?:wiki|zh-(?:tw|cn|hk|hant|hans))/.+", path) and ":" not in unquote(path):
            return base
    return ""



def browser_receipt(platform, url, identity):
    """Chrome 只新增 YouTube 社群貼文，影片與頻道頁不能作為本次回執。"""
    result = public_url(platform, url, identity)
    if platform == "youtube" and not result.startswith("https://www.youtube.com/post/"):
        return ""
    return result
