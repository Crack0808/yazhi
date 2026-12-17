"""從官方文件辨識作者自有文章的編輯器。只解析已回傳的文字，不請求候選網站。"""
from dataclasses import dataclass
import html
import re

from . import tag_guides
from .builder_links import _parts, _route


# 已逐份查核的站方文件。只有這批實際出現的官方主機可配對，入口不得由搜尋內容改寫。
WP_GUIDE = "https://wordpress.com/support/posts/tags/"
WP_EDITOR = "https://wordpress.com/post"
FLICKR_GUIDE = "https://www.flickrhelp.com/hc/en-us/articles/4404058631700-Tagging-your-Flickr-content"
FLICKR_UPLOAD = "https://www.flickr.com/upload"
_WIX_GUIDE = "https://support.wix.com/en/article/wix-blog-adding-and-setting-up-tags"
# 這是 Wix 文件提供的站點選擇器。由 Wix 依登入者選擇的網站填入站點 ID。
_WIX_SELECTOR = ("https://manage.wix.com/my-account/site-selector/?siteType=HtmlWeb"
                 "&actionUrl=https://www.wix.com/dashboard/{{metaSiteId}}/blog/tags?"
                 "&title=Go%20to%20Tags%20&buttonText=Manage+Tags")
_TUMBLR_GUIDE = "https://help.tumblr.com/knowledge-base/tagging-your-posts/"


@dataclass(frozen=True)
class Reference:
    host: str
    name: str
    editor: str
    guide: str
    archive: str
    action: str
    step: str


_VERIFIED = {
    "wordpress.com": Reference(
        "wordpress.com", "WordPress.com", WP_EDITOR, WP_GUIDE, WP_GUIDE, "新增文章",
        "選擇自己的網站，在文章設定展開「標籤」，輸入相關詞並選「建立」。公開文章的標籤會連到站內彙整頁。"),
    "wix.com": Reference(
        "support.wix.com", "Wix Blog", _WIX_SELECTOR, _WIX_GUIDE, _WIX_GUIDE, "管理標籤",
        "選擇自己管理的 Wix Blog，按 Create Tag。回到文章設定的 Tags 套用並公開發表，讀者即可點標籤瀏覽相關文章。"),
    "tumblr.com": Reference(
        "help.tumblr.com", "Tumblr", "https://www.tumblr.com/dashboard", _TUMBLR_GUIDE,
        "https://help.tumblr.com/knowledge-base/organizing-with-tags/", "開啟創作後台",
        "新增貼文，在編輯器底部點「#add tags」輸入相關詞並按 Enter。標籤頁在自己的部落格內，站外瀏覽受隱私設定限制。"),
}

_OWN = re.compile(
    r"\byour (?:own )?(?:blog(?: posts?)?|posts?|articles?|website|site|publications?)\b"
    r"|(?:自己|你|您|作者)(?:的)?(?:部落格|網誌|網站|文章|帖子|博客|网站)", re.I)
_NEW = re.compile(
    r"\b(?:creat(?:e|ing)|add(?:ing)?|enter|type|make) (?:a |your (?:own )?)?(?:new |custom )tags?\b"
    r"|\bcreat(?:e|ing) (?:a |your own )?tags?\b|(?:新增|建立|自訂|创建|自定义)(?:一個|新的?)?標籤"
    r"|(?:新增|创建|自定义)(?:一个|新的?)?标签", re.I)
_ARCHIVE = re.compile(
    r"\btag (?:archive(?: pages?)?|archives|pages?)\b|\bpage for (?:each|every) tag\b"
    r"|(?:標籤|标签)(?:彙整|歸檔|汇总|归档)?(?:頁面?|页面?)", re.I)
_GENERATED = re.compile(
    r"\b(?:each|every) tag (?:has|gets|creates)\b|\bpage for (?:each|every) tag\b"
    r"|\b(?:generates?|creates?) (?:a )?(?:public )?tag (?:archive|page)\b"
    r"|\bautomatically (?:creat|generat|appear|list|show|include|display)\w*\b"
    r"|(?:自動|自动)(?:產生|生成|建立|创建)|每(?:個|个)(?:標籤|标签)都", re.I)
_POST = re.compile(r"\b(?:posts?|articles?|stories|story)\b|文章|貼文|帖子", re.I)
_DENIED = re.compile(
    r"\b(?:cannot|can't|can’t|may not|must not|do not|does not|don't|doesn't|never|not allowed to|"
    r"not possible to|not automatically|no longer|not supported|not available|private only|existing tags only|"
    r"not visible|not allowed|not generated|not created|not appear|not create|not generate)\b"
    r"|\bonly (?:use|choose|select|add) (?:from )?(?:existing|predefined)\b"
    r"|\bonly (?:the )?(?:site )?(?:owner|admin|editor|moderator|staff)s? can\b"
    r"|不支援|不能|無法|不會|不公开|不公開|不再|僅限|只能選擇", re.I)
_LINK = re.compile(r'(?<!!)\[([^\[\]\r\n]{1,64})\]\(\s*<?([^\s()<>]{1,512})>?\s*\)')
_LABEL = re.compile(
    r"(?:(?:write|create|add|start) (?:a |an )?)?(?:new )?(?:blog )?(?:post|article|story)"
    r"|(?:open |go to )?(?:the )?(?:post|article|blog) editor|write|新增文章|撰寫文章|文章編輯器", re.I)
_EDITOR = re.compile(r"write|new-post|new-article|(?:posts?|articles?|stories)/(?:new|create|write)|"
                     r"(?:dashboard/)?(?:new|create)/(?:post|article|story)|(?:post|article)-editor")


def editor_url(url, domain):
    """只接受官網文章編輯器的固定 HTTPS 連結。禁止帶入標籤、查詢參數與使用者路徑。"""
    if url == WP_EDITOR and domain == "wordpress.com":
        return url
    parsed = _parts(url)
    if (parsed and parsed.hostname in (domain, "www." + domain, "app." + domain)
            and _EDITOR.fullmatch(_route(parsed.path))):
        return url
    return ""


def _owner(url):
    if url == WP_GUIDE:
        return "wordpress.com"
    # 有些服務的說明中心直接以 tags 作為文件名稱。只允許固定文件結尾。
    parsed = _parts(url)
    if parsed and re.fullmatch(r"(?:(?:help|support|docs|guide|articles)/)?(?:posts/)?tags/?", _route(parsed.path)):
        return tag_guides.owner(re.sub(r"(?:posts/)?tags/?$", "post-tagging", url))
    return tag_guides.owner(url)


def _near(pattern, text, *required):
    for match in pattern.finditer(text):
        part = text[max(0, match.start()-190):match.end()+190]
        if all(rule.search(part) for rule in required):
            return True
    return False


@dataclass
class Evidence:
    author: str = ""
    archive: str = ""
    editor: str = ""
    source: str = ""
    blocked: bool = False


class TagEditors:
    def __init__(self):
        self.providers = {}
        self.requests = 0
        self.partial = False

    def add(self, row, item, key):
        url = row["url"]
        domain = _owner(url)
        if not domain or item.get("url") != url:
            return
        body = html.unescape("\n".join(v[:60000] for v in (item.get("raw_content"), item.get("content"))
                                        if isinstance(v, str)))
        if not body or (key and key in body) or "tvly-" in body.lower():
            return
        text = " ".join(tag_guides._MARKUP.sub(" ", body).split())
        if not _POST.search(text) and not tag_guides._TAG.search(text):
            return
        ev = self.providers.setdefault(domain, Evidence())
        if tag_guides._TAG.search(text):
            if (_DENIED.search(row["title"]) or tag_guides._BLOCKED.search(text)
                    or _near(_DENIED, text, tag_guides._TAG)):
                ev.blocked = True
                return
            if tag_guides._TAG.search(row["title"]):
                if _near(_NEW, text, _OWN, _POST):
                    ev.author = url
                if _near(_ARCHIVE, text, _GENERATED, tag_guides._VISIBILITY, _POST, _OWN):
                    ev.archive = url
        # 作品編輯器連結可另見同一服務的寫作指引，不能從文件或目錄網址推算。
        if not ev.editor and _POST.search(text):
            for label, href in _LINK.findall(body):
                if not _LABEL.fullmatch(label.strip()):
                    continue
                if href.startswith("/") and not href.startswith("//"):
                    href = "https://" + _parts(url).hostname + href
                if editor_url(href, domain):
                    ev.editor, ev.source = href, url
                    break

    def save(self, conn, fetched):
        conn.execute("UPDATE author_tag_editors SET current=0")
        for domain, ev in self.providers.items():
            if ev.blocked:
                conn.execute("DELETE FROM author_tag_editors WHERE domain=?", (domain,))
            elif ev.author and ev.archive and ev.editor and ev.source:
                conn.execute("""INSERT OR REPLACE INTO author_tag_editors
                    (domain,editor,author_guide,archive_guide,editor_guide,fetched_at,current)
                    VALUES(?,?,?,?,?,?,1)""", (domain, ev.editor, ev.author, ev.archive, ev.source, fetched))

    def match_references(self, conn):
        """可以用現有快照重做比對，不讀取用戶關鍵字或重新查詢。"""
        hosts = dict(conn.execute("SELECT domain, fetched_at FROM builder_search WHERE topic='authors'"))
        for domain, ref in _VERIFIED.items():
            if ref.host in hosts and not self.providers.get(domain, Evidence()).blocked:
                conn.execute("""INSERT OR REPLACE INTO author_tag_editors
                    (domain,editor,author_guide,archive_guide,editor_guide,fetched_at,current)
                    VALUES(?,?,?,?,?,?,1)""", (domain, ref.editor, ref.guide, ref.archive, ref.guide, hosts[ref.host]))


def sites(conn):
    for row in conn.execute("SELECT * FROM author_tag_editors ORDER BY fetched_at DESC,domain"):
        domain, editor = row["domain"], row["editor"]
        docs = [row[k] for k in ("author_guide", "archive_guide", "editor_guide")]
        ref = _VERIFIED.get(domain)
        if ref:
            if editor != ref.editor or docs != [ref.guide, ref.archive, ref.guide]:
                continue
        elif not domain or not all(_owner(doc) == domain for doc in docs) or not editor_url(editor, domain):
            continue
        yield dict(id="author:" + domain, domain=domain, name=ref.name if ref else domain, entry=editor,
                   guide=docs[0], archive=docs[1], editor_guide=docs[2], source=dict(url=docs[2]),
                   kind="page", step=ref.step if ref else "在自己的文章加入相關新標籤。公開發表後，請從文章上的標籤查看彙整頁。",
                   action=ref.action if ref else "新增文章", evidence="official_match" if ref else "official_editor",
                   restriction="",
                   seen=row["fetched_at"], current=bool(row["current"]))
