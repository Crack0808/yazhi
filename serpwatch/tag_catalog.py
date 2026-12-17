"""離線辨識站方公開的標籤／主題總覽。僅保存目錄首頁，不跟隨或保存子項目。"""
import html
import re
from urllib.parse import urljoin, urlsplit

from .builder_links import _parts, _scope, _route

# 僅限固定目錄首頁，禁止從單一標籤、搜尋、說明或任何帶參數的網址推測入口。
_INDEX = re.compile(
    r"(?:(?:browse|explore|discover|photos|books|music|articles|stories|questions|popular|all|zeitgeist)/)?"
    r"(?:(?:browse|popular|all|explore|top)[-_])?"
    r"(?P<label>tags?|tag[-_]?(?:cloud|index|groups)|topics|subjects|標籤|标签|主題|主题)"
    r"(?:\.html?)?")
_TAG_TITLE = re.compile(r"\btags?\b|\btagcloud\b|標籤|标签", re.I)
_TOPIC_TITLE = re.compile(r"\b(?:topics|subjects)\b|主題|主题", re.I)
_REJECT = re.compile(r"\b(?:sign in|log in|help|guide|how (?:to|do|can)|tutorial|documentation|"
                     r"not found|forbidden|access denied|captcha|add(?:ing)?|creat(?:e|ing)|tagged with|search results)\b"
                     r"|說明中心|幫助中心|搜尋結果|搜索结果|如何|新增標籤|教學|登入後|沒有結果", re.I)
_SENSITIVE = re.compile(r"tvly-|www\.|[/\\?<>#{}%]|\b(?:token|api.key|key|secret)\s*[:=]", re.I)
_LINK = re.compile(r"(?<!!)\[([^\[\]\r\n]{1,100})\]\(\s*<?([^\s()<>]{1,512})>?(?:\s+\"[^\"\n]{0,180}\")?\s*\)")
_ITEM = re.compile(r"(?:(?:photos|books|music|articles|stories|questions|quotes)/)?"
                   r"(?P<label>tags?|tagged|topics?|subjects?)/(?P<name>[^/]+)")
_CLOUD = re.compile(r"\btag[ -]?cloud\b|標籤雲|标签云", re.I)
_NAV = re.compile(r"(?:(?:all|popular|browse|explore|view all) )?(?:tags|topics|subjects|tag cloud)"
                  r"|(?:全部|所有|熱門)?(?:標籤|主題|標籤雲)", re.I)


def directory_kind(url):
    parts = _parts(url)
    if not parts:
        return ""
    domain, prefix = _scope(parts.hostname)
    if not domain or (prefix not in ("", "www", "book", "books", "photos", "music", "news", "blog", "library")
                      and domain != "stackexchange.com"):
        return ""
    match = _INDEX.fullmatch(_route(parts.path))
    if not match:
        return ""
    return "topics" if match["label"] in ("topics", "subjects", "主題", "主题") else "tags"


def _title_ok(title, kind):
    pattern = _TAG_TITLE if kind == "tags" else _TOPIC_TITLE
    return (isinstance(title, str) and 0 < len(title) <= 170 and title.isprintable()
            and not _REJECT.search(title) and not _SENSITIVE.search(title) and bool(pattern.search(title)))


def _listed(url, kind, text):
    """只計算可辨識的同站分類數量。導覽列、重複項、外部連結不算。"""
    root = _parts(url).hostname.removeprefix("www.")
    paths, labels = set(), set()
    for link in _LINK.finditer(text):
        label, href = link.groups()
        if href.startswith("//") or any(c in href for c in ("?", "#", "\\")):
            continue
        try:
            target = _parts(urljoin(url, href))
        except ValueError:
            continue
        if not target or target.hostname.removeprefix("www.") != root:
            continue
        path = _route(target.path)
        match = _ITEM.fullmatch(path)
        if not match or (kind == "tags") != match["label"].startswith("tag"):
            continue
        label = label.strip(" *#").casefold()
        if not label or not any(c.isalpha() for c in label) or label in labels or match["name"] in paths:
            continue
        labels.add(label)
        paths.add(match["name"])
        if len(paths) >= 3:
            return True
    return False


def _navigation(row, text):
    """只讀取同站導覽實際提供的目錄連結，絕不裁切來源網址、猜路徑或跟隨子頁。"""
    origin = "https://" + urlsplit(row["url"]).hostname
    links = _LINK.findall(text)
    menu = {href for label, href in links if label.casefold() in {"trending", "explore", "browse", "popular", "熱門"}}
    for pos, (label, href) in enumerate(links):
        if not _NAV.fullmatch(label) or not href.startswith(("/", "https://")) or href.startswith("//"):
            continue
        url = origin + href if href.startswith("/") else href
        kind = directory_kind(url)
        if (not kind or not _title_ok(label, kind) or urlsplit(url).hostname.removeprefix("www.") != row["domain"]
                or url == row["url"]):
            continue
        # 目錄標題下方須有兩個不同分類，或另有獨立導覽項和至少一個同目錄分類。
        children = set()
        child_prefix = href.rstrip("/") + "/"
        prefix = r"tags?" if kind == "tags" else r"(?:topics?|subjects?|documents/in)"
        for name, dest in links[pos + 1:pos + 3]:
            if not name.strip():
                continue
            if (href in menu and dest.startswith(child_prefix)
                    and re.fullmatch(r"[\w-][\w’.-]*", dest[len(child_prefix):])):
                return url, "站內導覽 · " + label, kind
            target = _parts(origin + dest if dest.startswith("/") else dest)
            if not target or target.hostname.removeprefix("www.") != row["domain"]:
                continue
            route = _route(target.path)
            if re.fullmatch(prefix + r"/[^/]+", route):
                children.add(route)
        if len(children) == 2:
            return url, "站內導覽 · " + label, kind


class TagCatalog:
    def __init__(self):
        self.providers = {}
        self.requests = 0
        self.partial = False

    def add(self, row, item, key):
        url, title, domain = row["url"], row["title"], row["domain"]
        if item.get("url") != url:
            return
        raw = item.get("raw_content")
        body = html.unescape("\n".join(value[:150000] for value in (raw, item.get("content"))
                                       if isinstance(value, str))).strip()
        if (not body or (key and key in body) or "tvly-" in body.lower() or _REJECT.search(title)):
            return
        kind = directory_kind(url)
        if kind and _title_ok(title, kind):
            self.providers.setdefault(domain, None)
            # 圖書館等網站的互動標籤雲可能只有索引摘要，網址與標題均須明示 tag cloud。
            cloud = (not raw and _CLOUD.search(title)
                     and re.fullmatch(r"(?:.*/)?tag[-_]?cloud", _route(urlsplit(url).path)))
            if cloud or _listed(url, kind, body):
                if not self.providers[domain] or kind == "tags":
                    self.providers[domain] = (url, title, kind)
            return
        if not self.providers.get(domain) and isinstance(raw, str):
            entry = _navigation(row, html.unescape(raw[:150000]))
            if entry:
                self.providers[domain] = entry

    def save(self, conn, fetched):
        conn.execute("UPDATE tag_catalogs SET current=0")
        for domain, entry in self.providers.items():
            if entry:
                conn.execute("""INSERT OR REPLACE INTO tag_catalogs
                    (domain,entry,title,kind,fetched_at,current) VALUES(?,?,?,?,?,1)""",
                    (domain, *entry, fetched))


def sites(conn):
    for row in conn.execute("SELECT * FROM tag_catalogs"):
        domain, entry, kind, title = (row[k] for k in ("domain", "entry", "kind", "title"))
        if (not kind or directory_kind(entry) != kind or _parts(entry).hostname.removeprefix("www.") != domain
                or not _title_ok(title, kind)):
            continue
        yield dict(id="catalog:" + domain, name=domain, domain=domain, title=title, entry=entry,
                   kind=kind, evidence="public_catalog", action="開啟目錄", restriction="",
                   source=dict(url=entry), seen=row["fetched_at"], current=bool(row["current"]))
