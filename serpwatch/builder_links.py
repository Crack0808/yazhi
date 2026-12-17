"""只檢查搜尋結果裡的公開說明及建頁連結，不要求 DNS、不跟隨網址。"""
import re
from urllib.parse import unquote, urljoin, urlsplit

from .domain_scan import normalize_domain


# 網域邊界採保守規則。無法判斷的多層後綴、共用託管服務均不跨主機配對。
_SUFFIXES = frozenset("""
    com.tw org.tw net.tw idv.tw co.uk org.uk me.uk com.au net.au org.au co.nz
    com.hk com.sg com.cn net.cn org.cn co.jp co.kr co.in com.my co.id co.th
    com.br com.mx com.ar com.tr co.za co.il com.ph com.vn com.ua com.pl
""".split())
_RESERVED = frozenset("""
    localhost local localdomain arpa home internal lan onion invalid example test alt
    intranet corp private
""".split())
_SHARED = frozenset("""
    github.io gitlab.io pages.dev vercel.app netlify.app firebaseapp.com web.app
    wordpress.com wixsite.com weebly.com blogspot.com notion.site githubusercontent.com
    tumblr.com gitbook.io substack.com webflow.io carrd.co readthedocs.io
    localtest.me sslip.io nip.io
""".split())
_DOCS = frozenset("help helpcenter help-center docs support guide guides kb manual learn documentation".split())
_APP = frozenset("app dashboard editor studio builder start signup account accounts home manage create".split())
_LOCALE = re.compile(r"(?:zh|en|ja|ko|es|de|pt|it|fr|ru|ar|th|vi|tr|id|nl|pl)(?:[-_](?:hant|hans))?(?:[-_][a-z]{2})?")
_GUIDE = frozenset("""
    help help-center helpcenter docs documentation support learn guide guides manual
    tutorials tutorial kb hc articles article knowledge-base knowledgebase features feature
    product products websites website sites pages builder publish publishing create build
    getting-started get-started how-to resources pricing plans faq
""".split())
_UNSAFE = re.compile(
    r"(?:^|/)(?:blog|blogposts?|posts?)(?:$|/)|"
    r"(?:^|[-_/])(?:reviews?|comparisons?|compare|news|forum|community|comments?|"
    r"profiles?|users?|accounts?|admin|wp-admin|api|auth|login|sign-in|signin|signup|register|redirect|"
    r"logout|delete|remove|token|callback|settings|dashboard|password|oauth|invite)(?:$|[-_/.])"
)
_ONBOARD = re.compile(
    r"(?:(?:user|users|account|accounts|auth)/)?(?:sign[-_]?up|join|register|create[-_]account)"
    r"|(?:signup|register)/start"
    r"|(?:app|dashboard|studio|editor|builder|workspace|onboarding|templates?|themes?|designs?|"
    r"start|get[-_]started|start[-_]free|build|new|create|write|website-builder|site-builder|prompt-input)"
    r"|(?:create|new|build|start)[-_/](?:website|site|page|blog|project|story|portfolio|post)"
    r"|(?:app|dashboard|studio|builder|editor|sites?|websites?|pages?|blogs?|projects?|posts?|stories|"
    r"workspace|templates?)/(?:new|create|start|build|templates?|websites?|sites?|themes?|editor|dashboard)"
)


def _parts(url):
    if (not isinstance(url, str) or not url or len(url) > 2048 or not url.isprintable()
            or re.search(r'[\s\\?#<>"\']|%(?![89a-fA-F][\da-fA-F])', url)):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (parts.scheme != "https" or not host or not host.isascii() or parts.netloc.lower() != host
                or normalize_domain(host) != host or "xn--" in host):
            return None
        path = unquote(parts.path, errors="strict")
    except ValueError:
        return None
    if (not re.fullmatch(r"[\w./-]*", path) or "//" in path or any(p in (".", "..") for p in path.split("/"))):
        return None
    return parts


def _scope(host):
    labels = host.split(".")
    tail = ".".join(labels[-2:])
    if (labels[-1] in _RESERVED or tail in _SHARED
            or (len(labels[-1]) == 2 and labels[-2] in {"com", "co", "net", "org", "ac", "gov", "edu"}
                and tail not in _SUFFIXES)):
        return "", ""
    count = 3 if tail in _SUFFIXES else 2
    if len(labels) not in (count, count + 1):
        return "", ""
    return ".".join(labels[-count:]), labels[0] if len(labels) > count else ""


def _route(path):
    chunks = unquote(path).strip("/").lower().split("/")
    return "/".join(chunks[1:] if _LOCALE.fullmatch(chunks[0]) else chunks)


def publisher(url, *, tutorial=False):
    """回傳可辨識的官網或說明中心所屬網域，無法辨識時回傳空字串。"""
    parts = _parts(url)
    if not parts:
        return ""
    domain, prefix = _scope(parts.hostname)
    path = _route(parts.path)
    # 只在已有同站建頁說明時使用官方操作教學，不接受任意作者頁或評測。
    if (tutorial and domain and prefix in ("", "www") and path.startswith("blog/")
            and not _UNSAFE.search(path[5:]) and re.fullmatch(
                r"(?:how-to-)?(?:make|build|create|publish|start)-(?:[a-z0-9]+-){0,6}(?:website|site|blog|portfolio|page)"
                r"(?:-for-beginners)?", path[5:])):
        return domain
    if not domain or _UNSAFE.search(path):
        return ""
    if prefix in _DOCS:
        return domain
    if prefix not in ("", "www"):
        return ""
    if re.fullmatch(r"(?:link-in-bio|bio-pages|bio-link)(?:/[a-z0-9-]{1,32})?|"
                    r"solutions/(?:portfolio|blog|website-builder)", path):
        return domain
    first = path.split("/")[0].removesuffix(".html")
    if (not first or first in _GUIDE or re.fullmatch(
            r"(?:free-|online-)?(?:website|site|page|portfolio|web|landing-page)-builder"
            r"|(?:how-to-)?(?:create|build|publish)-(?:a-|your-|free-)*(?:website|site|page|portfolio)", first)):
        return domain
    return ""


def faq_owner(url):
    """同站 FAQ 只可提供應用程式的註冊連結線索，不可提供建頁或發佈證據。"""
    parts = _parts(url)
    if not parts or _route(parts.path) != "faq":
        return ""
    domain, prefix = _scope(parts.hostname)
    return domain if prefix else ""


def entry_url(guide_url, href, *, tutorial=False):
    """只解析原文連結。保留同一服務明確的建頁、範本或註冊路徑，不猜入口。"""
    domain = publisher(guide_url, tutorial=tutorial)
    if (not domain or not isinstance(href, str) or not href or len(href) > 1024
            or not href.isascii() or not href.isprintable() or re.search(r'[\s\\?#%]|(?:^|/)\.\.(?:/|$)', href)
            or "//" in href.lower().removeprefix("https://")
            or (":" in href and not re.match(r"https://[a-z0-9]", href, re.I))):
        return ""
    try:
        target = _parts(urljoin(guide_url, href))
    except ValueError:
        return ""
    if not target:
        return ""
    owner, prefix = _scope(target.hostname)
    if owner != domain or (prefix not in ("", "www") and prefix not in _APP
                           and target.hostname != urlsplit(guide_url).hostname):
        return ""
    route = _route(target.path)
    if not ((not route and prefix in _APP) or _ONBOARD.fullmatch(route)):
        return ""
    return "https://" + target.hostname + target.path
