"""從官方文件與 Tavily 已回傳的公開彙整證據辨識全站標籤，不探測或組合標籤網址。"""
from dataclasses import dataclass
import html
import re

from . import tag_guides
from .builder_links import _parts, _route
from .host_entries import ENTRIES
from .tag_editors import FLICKR_GUIDE, FLICKR_UPLOAD


def retained():
    # 固定參考不參與搜尋計數、外鏈門檻或歷史結果。
    return [dict(name="Goodreads", entry="https://www.goodreads.com/quotes",
                 guide="https://www.goodreads.com/community/guidelines", action="瀏覽引言",
                 rules="https://www.goodreads.com/topic/show/23196766-delete-my-quotes-please",
                 step="標籤頁可瀏覽全站引言。Add A Quote 限有出版作品的作者或知名人士的引言，"
                      "能否提交取決於帳號權限。站方禁止濫用功能做推廣。")]


@dataclass(frozen=True)
class Workspace:
    name: str
    guide: str
    archive: str
    entry: str
    action: str
    step: str


_IG = "https://help.instagram.com/351460621611097"
_FLICKR_ARCHIVE = "https://www.flickr.com/help/forum/en-us/72157665706364845/"
_VOCUS = "https://vocus.cc/help_center/fa-bu-gong-ju-ru-he-shi-yong"
_WIKI_GUIDE = "https://www.lesswrong.com/posts/E6CF8JCQAWqqhg7ZA/wiki-tag-faq"
# 官方說明與對應的作品管理工具，禁止搜尋內容改寫已知入口。
_WORKSPACES = {
    "instagram.com": Workspace(
        "Instagram", _IG, _IG, "https://www.instagram.com/", "開啟 Instagram",
        "登入後選「建立 → 貼文」，在自己相片或影片的說明中加入相關主題標籤。"
        "公開帳戶的作品有機會顯示在跨帳戶的標籤頁。瀏覽時可能需要登入。"),
    "flickr.com": Workspace(
        "Flickr", FLICKR_GUIDE, _FLICKR_ARCHIVE, FLICKR_UPLOAD, "上傳相片",
        "在自己的相片頁選 Add tags，加入描述照片的標籤。標籤頁彙整不同作者的相片，"
        "只有公開且允許搜尋的作品才有機會顯示。"),
    "vocus.cc": Workspace(
        "方格子 vocus", _VOCUS, _VOCUS, ENTRIES["vocus"].url, "開啟方格子",
        "登入並建立沙龍後，點「創作」選文章或貼文，在發佈設定填入相關的「關鍵字」。"
        "本次配對依據為方格子發佈說明與多位作者的公開彙整內容。"),
    "lesswrong.com": Workspace(
        "LessWrong", _WIKI_GUIDE, _WIKI_GUIDE, "", "官方說明",
        "主題頁彙整相關討論。社群維護百科條目，站方審查新增的標籤及標註紀錄。"
        "僅列規範，未核實帳號的編輯權限。"),
}
# 同一份文件的官方網址別名，依完整連結配對。單獨命中平台網域不足以採信。
_KNOWN_GUIDES = {
    _IG: "instagram.com",
    "https://www.facebook.com/help/instagram/351460621611097": "instagram.com",
    FLICKR_GUIDE: "flickr.com",
    FLICKR_GUIDE.replace("Tagging-your", "Adding-tags-to-your"): "flickr.com",
    _WIKI_GUIDE: "lesswrong.com",
}

_PAGE = re.compile(r"\b(?:hash)?tags? pages?\b|(?:標籤|标签)(?:頁面?|页面?|專頁)", re.I)
_ACROSS = re.compile(
    r"\b(?:site[- ]?wide|platform[- ]?wide|across (?:the |our )?(?:platform|site|network)|"
    r"(?:from|by) (?:all |other |different |multiple )(?:users|creators|members|authors|accounts|artists|writers)|"
    r"all photos and videos people have uploaded)\b"
    r"|全站|全平台|跨(?:帳號|帳戶|作者|用戶)|(?:不同|所有|其他)(?:的)?(?:創作者|作者|使用者|用戶|用户|帳號|帳戶)"
    r"(?:的|發表|發布|上傳|創作)", re.I)
_OWN = re.compile(r"\byour (?:own )?(?:public )?(?:posts?|photos?|images?|articles?|videos?|works?|captions?|content|"
                  r"uploads?|stor(?:y|ies)|projects?|artwork)\b"
                  r"|(?:your own|custom|new) (?:hash)?tags?\b|(?:自己|你的|您的|自己的).{0,12}(?:文章|照片|相片|影片|貼文|作品|帖子)", re.I)
_SHARED = re.compile(r"\b(?:show|contain|see|display|feature|list|find|view|collect|gather|include|browse|discover|appear)\w*\b"
                     r"|瀏覽|顯示|显示|展示|查看|彙整|匯集|收錄|看到|列出", re.I)
_LIMIT = re.compile(
    r"\b(?:your (?:own )?(?:blog|site|website) only|only (?:your|existing|predefined)|"
    r"only (?:use|add|choose|select) (?:from )?(?:existing|predefined)|"
    r"(?:does|do|will) not (?:show|display|include|list|collect)|"
    r"(?:shows?|displays?|lists?|includes?) (?:just )?your (?:own )?(?:posts?|photos?|work|articles?) only|"
    r"only (?:on|within) your|cannot (?:create|add)|can(?:not|.t) (?:create|add) (?:new |custom )?(?:hash)?tags?|"
    r"private (?:group|workspace)|members.only|app.only|only in the app|not (?:a |an )?(?:public |site.wide )?(?:hash)?tag page|"
    r"not (?:visible|available|shown|displayed)|no longer (?:available|supported)|"
    r"not across (?:the )?(?:network|platform|site)|(?:within|on) your (?:own )?(?:site|blog)|"
    r"no (?:public )?(?:hash)?tag pages?|existing tags only|cannot be (?:created|added))\b"
    r"|僅限|只能選擇|僅供自己|不支援|無法新增|不會顯示|僅在應用程式|並非全站|個人部落格"
    r"|只(?:會)?(?:顯示|收錄|彙整)(?:自己|個人|本人|你的)|只能(?:使用|新增|加入)既有", re.I)
_SENTENCE = re.compile(r"[.!?。！？\n]+")
_LOCAL = re.compile(r"\b(?:private (?:group|workspace)|(?:within|on) your (?:own )?(?:site|blog)|"
                    r"your (?:own )?(?:blog|site|website) only)\b|個人部落格|私人群組|私人工作區", re.I)
_WORK_LINK = re.compile(
    r"(?<!!)\[(?:manage (?:your |my )?(?:posts|photos|works|videos)|(?:my|your) (?:studio|workspace|uploads)|"
    r"creator (?:studio|dashboard)|創作者中心|作品管理|管理我的作品)\]\(([^\s()]{1,300})\)", re.I)
_WORK_PATH = re.compile(r"(?:creator(?:s)?/(?:studio|dashboard)|studio|my/(?:works|posts|photos|videos|uploads)|"
                        r"dashboard/(?:works|posts|photos|videos|uploads))")


def _workspace(url, domain):
    """僅接受同站個人作品管理頁。拒收標籤、投稿、重導與搜尋網址。"""
    parts = _parts(url)
    return bool(parts and parts.hostname in (domain, "www." + domain, "studio." + domain)
                and _WORK_PATH.fullmatch(_route(parts.path)))


def _owner(url):
    domain = tag_guides.owner(url)
    if not domain or domain in {"goodreads.com", "google.com", "flickrhelp.com"}:
        return ""
    path = _route(_parts(url).path)
    if re.search(r"(?:^|/)(?:t|discussions?|forum|answers?|hashtag|tag|topics?|results|redirect)(?:/|$)", path):
        return ""
    return domain


def _near(text, pattern, *criteria):
    for match in pattern.finditer(text):
        context = text[max(0, match.start()-180):match.end()+180]
        if all(test.search(context) for test in criteria):
            return True
    return False


def _vocus_collection(row, raw):
    # 只解析回傳的站方彙整清單。不儲存標籤詞、作品網址、作者或個人識別資料。
    if not (row["url"].startswith("https://vocus.cc/") and row["title"].startswith("#")
            and row["title"].endswith(" - 推薦內容｜方格子 vocus")
            and re.match(r"含有「[^」\n]{1,100}」共 [\d,]+ 篇內容", raw.lstrip())):
        return False
    authors = re.findall(r"\]\(/user/([a-f0-9]{24})\)", raw)
    articles = re.findall(r"\]\(/article/([a-f0-9]{24})\)", raw)
    return len(set(authors)) >= 2 and len(set(articles)) >= 2


@dataclass
class Evidence:
    guide: str = ""
    archive: str = ""
    blocked: bool = False
    verified: bool = False
    workspace: str = ""


class SitewideTags:
    def __init__(self):
        self.providers = {}
        self.requests = 0
        self.partial = False

    def add(self, row, item, key):
        url = row["url"]
        known = _KNOWN_GUIDES.get(url)
        domain = known or _owner(url)
        if item.get("url") != url:
            return
        if url.startswith("https://vocus.cc/"):
            raw = item.get("raw_content")
            if (isinstance(raw, str) and not (key and key in raw) and "tvly-" not in raw.lower()
                    and _vocus_collection(row, raw[:60000])):
                self.providers.setdefault("vocus.cc", Evidence()).verified = True
            return
        # 不儲存第三方代管文件、論壇發言、查詢參數、引言標籤或單一使用者的頁面。
        if (not domain or domain == "goodreads.com"
                or not tag_guides._TAG.search(row["title"])
                or (domain == "facebook.com" and "instagram" in row["title"].lower())):
            return
        raw = html.unescape(" ".join(part[:60000] for part in (item.get("raw_content"), item.get("content"))
                                     if isinstance(part, str)))
        if not raw or (key and key in raw) or "tvly-" in raw.lower():
            return
        text = " ".join(tag_guides._MARKUP.sub(" ", raw).split())
        if not tag_guides._TAG.search(text):
            return
        ev = self.providers.setdefault(domain, Evidence())
        # 私人工作區、個人網誌各有自己的限制，不能據此撤銷同站的公開功能。
        if _LOCAL.search(row["title"]) or _LOCAL.search(text):
            return
        if (tag_guides._BLOCKED.search(text) or tag_guides._BLOCKED.search(row["title"])
                or _LIMIT.search(text) or _LIMIT.search(row["title"])):
            ev.blocked = True
            return
        if not tag_guides._CONTENT.search(text):
            return
        if known:
            # 已核實的作者文件仍須描述標籤操作。跨作者範圍以各自的站方說明再佐證。
            if url == _WIKI_GUIDE:
                if (_PAGE.search(text) and "all posts tagged" in text.lower()
                        and "all users can both apply, create" in text.lower() and "reviewed by the LessWrong team" in text):
                    ev.verified = True
            elif tag_guides._AUTHOR.search(text) and tag_guides._VISIBILITY.search(text):
                ev.verified = True
            return
        if _near(text, tag_guides._AUTHOR, _OWN, tag_guides._CONTENT) and not ev.workspace:
            ev.guide = url
            # 只從同一份作者說明取明列的管理入口，找不到就只顯示文件。
            ev.workspace = next((href for href in _WORK_LINK.findall(raw)
                                 if _workspace(href, domain)), "")
        # 同一句必須明說跨作者彙整，避免把隔壁句的全站搜尋誤認為標籤頁。
        if any(_near(sentence, _PAGE, _ACROSS, tag_guides._CONTENT, tag_guides._VISIBILITY, _SHARED)
               for sentence in _SENTENCE.split(text)):
            ev.archive = url

    def save(self, conn, fetched):
        conn.execute("UPDATE sitewide_tags SET current=0")
        for domain, ev in self.providers.items():
            if ev.blocked:
                conn.execute("DELETE FROM sitewide_tags WHERE domain=?", (domain,))
                continue
            if ev.verified:
                workspace = _WORKSPACES[domain]
                guide, archive = workspace.guide, workspace.archive
            elif ev.guide and ev.archive:
                guide, archive = ev.guide, ev.archive
            else:
                continue
            conn.execute("""INSERT OR REPLACE INTO sitewide_tags
                (domain,author_guide,archive_guide,verified,fetched_at,current,workspace) VALUES(?,?,?,?,?,1,?)""",
                (domain, guide, archive, int(ev.verified), fetched, "" if ev.verified else ev.workspace))


def sites(conn):
    for row in conn.execute("SELECT * FROM sitewide_tags ORDER BY fetched_at DESC,domain"):
        domain, guide, archive = (row[key] for key in ("domain", "author_guide", "archive_guide"))
        if not domain or domain == "goodreads.com":
            continue
        if row["verified"]:
            ref = _WORKSPACES.get(domain)
            if not ref or ref.guide != guide or ref.archive != archive:
                continue
        else:
            if _owner(guide) != domain or _owner(archive) != domain:
                continue
            ref = None
        entry = ref.entry if ref else row["workspace"] if _workspace(row["workspace"], domain) else ""
        step = ("在自己的公開作品上使用符合內容的標籤。請依平台規範及帳戶權限操作。" if entry else
                "官方說明提到作者可替自己的作品加標籤，且有跨作者的公開標籤頁。尚未核實創作入口。")
        yield dict(id="sitewide:" + domain, name=ref.name if ref else domain, domain=domain,
                   kind="page", guide=guide, archive=archive, entry=entry,
                   action=ref.action if ref else ("管理我的作品" if entry else "官方說明"),
                   step=ref.step if ref else step,
                   evidence="official_match" if ref else "official_docs", restriction="", source=dict(url=guide),
                   seen=row["fetched_at"], current=bool(row["current"]))
