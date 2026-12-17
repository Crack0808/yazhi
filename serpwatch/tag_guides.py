"""辨識作者標籤教學。只讀取 Tavily 交付的文件，不開啟標籤頁、不產生連結。"""
from dataclasses import dataclass
import html
import re

from .builder_links import _parts, _route, _scope

# 只接受平台說明中心。共用託管服務的任意子站不可作為官方文件。
_HELP = {"help", "helpcenter", "help-center", "support", "docs", "knowledgebase"}
_ROOTS = _HELP | {"hc", "documentation", "manual", "guides"}
_REJECT = re.compile(
    r"(?:^|/)(?:tag|tagged|hashtag|tags|hashtags|topics?)(?:/|$)"
    r"|(?:^|/)(?:search|results?|explore|browse|discover|query|go|out|links?|share|view|preview)(?:/|$)"
    r"|(?:^|/)(?:community|users?|posts?|threads?|discussion|forums?|questions|comments?|redirect|"
    r"accounts?|login|signup|logout|oauth|settings|admin|api|profile|author|groups?|status|blog)(?:/|$)")
_NAMES = {"tumblr.com": "Tumblr", "facebook.com": "Facebook", "instagram.com": "Instagram", "x.com": "X"}


def owner(url):
    parts = _parts(url)
    if not parts:
        return ""
    domain, prefix = _scope(parts.hostname)
    route = _route(parts.path)
    if not route or _REJECT.search(route):
        return ""
    # 共用服務只有保留的支援主機可代表平台。Meta 的文件依產品分開計算。
    if parts.hostname == "help.tumblr.com" and route.startswith("knowledge-base/"):
        return "tumblr.com"
    if domain == "facebook.com" and prefix in ("www", "") and route.startswith("help/instagram/"):
        return "instagram.com"
    if not domain or domain in {"zendesk.com", "freshdesk.com", "helpscoutdocs.com", "intercom.help"}:
        return ""
    head, _, tail = route.partition("/")
    if prefix in _HELP or (prefix in ("", "www") and head in _ROOTS and tail):
        return domain
    return ""


_AUTHOR = re.compile(
    r"\b(?:use|add|include|enter|insert|type|write|adding|using)\b[^.!?]{0,55}\b(?:hash)?tags?\b"
    r"|\btag(?:ging)? (?:your|a|an|the)\b|(?:加入|增加|新增|使用|添加|加上|輸入).{0,18}(?:標籤|标签)", re.I)
_CONTENT = re.compile(
    r"\b(?:posts?|photos?|images?|articles?|stories|story|videos?|works?|projects?|publications?|artwork|"
    r"tweets?|content|uploads?|entries|entry|captions?)\b|貼文|文章|相片|照片|作品|影片|帖子|发文", re.I)
_VISIBILITY = re.compile(
    r"\b(?:public(?:ly)?|everyone|anyone)\b|公開|公开|任何人", re.I)
_COLLECTION = re.compile(
    r"\b(?:see|view|find|show|display|list|browse|discover)\w* (?:you )?(?:all |other |more )?"
    r"(?:public )?(?:posts?|photos?|videos?|articles?|works?|stories|tweets?|content)"
    r"[^.!?]{0,80}\b(?:hash)?tags?\b|(?:所有|其他|相同|同一).{0,25}(?:標籤|标签).{0,16}(?:文章|貼文|帖子|作品)", re.I)
_FORMATS = {
    "page": re.compile(r"\b(?:hash)?tag pages?\b|(?:標籤|标签)(?:頁面|页面|專頁)", re.I),
    "feed": re.compile(r"\b(?:hash)?tag(?:['’]s)? feed\b|(?:標籤|标签)(?:動態|动态)", re.I),
    "search": re.compile(r"\b(?:visible|appear) in global tag searches\b", re.I),
    "related": _COLLECTION,
}
_STEPS = {
    "page": "公開作品可依相關標籤彙整到標籤頁，顯示範圍依帳戶設定而定。",
    "feed": "帶有主題標籤的貼文可進入標籤動態，仍受貼文受眾與追蹤設定限制。",
    "search": "公開貼文可在全站標籤搜尋中顯示，需允許其他人搜尋作品。",
    "related": "讀者可透過作品上的主題標籤瀏覽相關公開內容。",
}


def _format(text):
    for kind, pattern in _FORMATS.items():
        for match in pattern.finditer(text):
            nearby = text[max(0, match.start()-320):match.end()+320]
            if kind == "search" or (_VISIBILITY.search(nearby) and _CONTENT.search(nearby)):
                return kind
    return ""


_BLOCKED = re.compile(
    r"\b(?:private only|only visible to you|not publicly visible|members only|cannot add tags|"
    r"tags are private|tags are no longer supported|only administrators can|internal use only|"
    r"not available to the public|not visible to the public|not public|private tag page|no public tag page|"
    r"does not (?:have|support|offer) (?:a )?public (?:hash)?tag|only (?:for|visible to) (?:staff|members)|"
    r"cannot (?:use|include) (?:hash)?tags|(?:hash)?tags? (?:is|are) (?:not allowed|disabled)|"
    r"only (?:admins|moderators|staff) can)\b|僅自己可見|僅限管理員|無法公開|不對外開放", re.I)
_TAG = re.compile(r"\b(?:hash)?tag(?:s|ging)?\b|標籤|标签", re.I)
_MARKUP = re.compile(r"\]\([^\n)]{0,1500}\)|https?://\S+|[\[\]*_#`]")


@dataclass
class Guide:
    author: str = ""
    public: str = ""
    kind: str = ""
    blocked: bool = False


class TagGuides:
    def __init__(self):
        self.providers = {}
        self.requests = 0
        self.partial = False

    def add(self, row, item, key):
        url = row["url"]
        domain = owner(url)
        if not domain or not _TAG.search(row["title"]):
            return
        if domain == "facebook.com" and "instagram" in row["title"].lower():
            return
        parts = [value[:60000] for value in (item.get("content"), item.get("raw_content")) if isinstance(value, str)]
        raw = html.unescape(" ".join(parts))
        if not raw or (key and key in raw) or "tvly-" in raw.lower():
            return
        text = " ".join(_MARKUP.sub(" ", raw).split())
        if not _TAG.search(text) or not _CONTENT.search(text):
            return
        ev = self.providers.setdefault(domain, Guide())
        if _BLOCKED.search(text):
            ev.blocked = True
            return
        if not ev.author and _AUTHOR.search(text):
            ev.author = url
        if not ev.public:
            kind = _format(text)
            if kind:
                ev.public, ev.kind = url, kind

    def save(self, conn, fetched):
        conn.execute("UPDATE tag_guides SET current=0")
        for domain, ev in self.providers.items():
            if ev.blocked:
                conn.execute("DELETE FROM tag_guides WHERE domain=?", (domain,))
            elif ev.author and ev.public:
                conn.execute("""INSERT OR REPLACE INTO tag_guides
                    (domain,author_guide,public_guide,kind,fetched_at,current) VALUES(?,?,?,?,?,1)""",
                    (domain, ev.author, ev.public, ev.kind, fetched))


def sites(conn):
    for row in conn.execute("SELECT * FROM tag_guides"):
        domain = row["domain"]
        entry, public = row["author_guide"], row["public_guide"]
        if not domain or owner(entry) != domain or owner(public) != domain or row["kind"] not in _STEPS:
            continue
        yield dict(id="tag-guide:" + domain, name=_NAMES.get(domain, domain), domain=domain, entry=entry, guide=public,
                   step=_STEPS[row["kind"]], kind=row["kind"],
                   evidence="official_tags", action="操作說明", restriction="", source=dict(url=entry),
                   seen=row["fetched_at"], current=bool(row["current"]))
