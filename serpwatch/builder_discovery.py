"""僅解析 Tavily 提供的公開建站服務資料。完全離線，不請求、測試或提交候選站的表單。"""
import html
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .builder_links import entry_url, faq_owner, publisher
from .domain_scan import normalize_domain
from .hosts import SERVICES


# 這些既有平台另有人工維護的指南與限制，避免經由探索流程重複加入。
KNOWN = {h.removeprefix("www.") for s in SERVICES.values()
         for h in (s.company, s.host.split("/")[0], urlsplit(s.guide).hostname)}
KNOWN.update({"notion.so", "carrd.com", "google.com", "adobe.com"})

# 需要同時看到「這是建頁服務」「能自行建立」「允許公開」及託管網址範例。
_PRODUCT = re.compile(
    r"\b(?:web\s?sites?|site builder|landing pages?|web\s?pages?|portfolio|blog(?:ging)?|your (?:own )?(?:site|page)|"
    r"free (?:site|page)|personal (?:site|page)|bio (?:site|page)|link[- ]in[- ]bio|creator page|profile page|"
    r"business page|public page|online store)\b|架站|建站|網站|网页|网站|網頁|個人頁|主页|主頁|作品集|部落格|博客|公開頁面|公开页面", re.I)
_CREATE = re.compile(
    r"\b(?:create|make|build|design|start|publish|launch|set up|customize|create your own|get your (?:page|site)|"
    r"site builder|website builder|page builder)\b|建立|創建|创建|架設|架站|搭建|建站|製作|制作|新增|發[布佈]|发布", re.I)
_PUBLIC = re.compile(
    r"\b(?:public(?:ly)?|publish(?:ing|ed)?|go live|share (?:it|your).{0,55}(?:anywhere|everyone|world|online)|"
    r"anyone (?:can|with)|visible to (?:all|everyone)|free (?:hosted )?subdomain|your page on|"
    r"live (?:site|website)|launch your (?:site|website)|online for everyone)\b|公開|公开|任何人|所有人|"
    r"發[布佈](?:到|至)?(?:網路|網站|網頁|上線)|发布(?:到|至)?(?:网络|网站|网页|上线)|免費子網域|免费子域名", re.I)
_NEGATIVE = re.compile(
    r"\b(?:private only|only (?:available|visible) to (?:members|employees)|invite[- ]only|"
    r"(?:cannot|can't|can not|not able to|not allowed to|no longer (?:possible to|support)) publish|"
    r"(?:private|staging|preview|testing|internal)[- ]only|(?:staging|preview) (?:subdomain|domain|environment)|"
    r"(?:for )?(?:private|internal) (?:sharing|use) only|(?:only|exclusively) (?:private|internal)|"
    r"(?:publishing|public access) (?:requires|is restricted to) (?:a )?(?:paid|premium)|"
    r"(?:paid (?:plan|subscription)|upgrade) (?:is )?(?:required|needed) to publish|"
    r"not (?:publicly accessible|indexed by search engines)|noindex|not open for (?:registration|signups?)|"
    r"(?:must|need to) (?:pay|upgrade) to publish|(?:only|exclusively) (?:on|for) paid plans)\b|"
    r"僅限(?:內部|會員|受邀)|仅限(?:内部|会员|受邀)|(?:無法|不能|禁止|不允許|不允许)(?:公開|公开|發佈|發布|发布|索引)|"
    r"(?:付費|付费|升級|升级).{0,10}(?:才|方)(?:能|可)(?:發佈|發布|发布|公開|公开)", re.I)
_REVIEW = re.compile(
    r"\b(?:best \d+|top \d+|best (?:free )?(?:website|site|page|blog) builders|reviews?|alternatives|"
    r"vs\.?|comparison|compared|roundup|guest post|user forum|community forum)\b|評比|評測|评测|排行榜|懶人包|懒人包|平台推薦|平台推荐", re.I)

# 單一按鈕的文字與 href 必須同時符合。忽略外站、任意註冊網址及推測路徑。
_MARKDOWN = re.compile(r"(?<!!)\[([^\[\]\r\n]{1,110})\]\(\s*<?([^\s()<>]{1,500})>?(?:\s+\"[^\"\n]{0,160}\")?\s*\)")
_HTML_LINK = re.compile(r"""<a\b[^>]{0,350}?\bhref\s*=\s*["']([^"']{1,500})["'][^>]{0,250}>([^<]{1,110})</a>""", re.I)
_ACTIONS = {
    "build": ("前往建頁", re.compile(r"(?:create|build|make|start|launch|design|get|publish|claim|set up)\b.{0,45}\b(?:web\s?site|web\s?page|site|page|blog|portfolio|profile|store)\b|(?:建立|新增|開始|創建|创建|开始|製作|免费|免費).{0,12}(?:網站|网站|頁面|页面|網頁|网页|架站|建站|部落格|博客|作品集)", re.I)),
    "template": ("選擇範本", re.compile(r"\btemplates?\b|範本|模板", re.I)),
    "workspace": ("開啟工作區", re.compile(r"\b(?:open editor|dashboard|workspace|start building|start creating)\b|工作區|進入編輯器|開始製作", re.I)),
    "start": ("開始使用", re.compile(r"\b(?:sign up|signup|register|create (?:an? |your )?(?:free )?account|get started|start (?:for )?free|try (?:it )?free|start now|join for free)\b|註冊|注册|開始使用|立即開始|立即体验|免费开始|免費開始", re.I))
}


def _links(markup):
    links = _MARKDOWN.findall(markup)
    links += [(label, href) for href, label in _HTML_LINK.findall(markup)]
    return links[:180]


def _buttons(url, links):
    for label, href in links:
        action = next((k for k, (_, pattern) in _ACTIONS.items() if pattern.search(label)), None)
        if action:
            dest = entry_url(url, href, tutorial=True)
            if dest and dest != url:
                yield action, dest


# 網址形式必須由說明頁明列。禁止將官網排名當成另一個作品網域的排名。
_PLACEHOLDER = (
    r"(?:your[-_]?(?:user[-_]?)?(?:name|site(?:name)?|blog(?:name)?|page|domain|brand|business|project|slug|company|portfolio|link|id)|"
    r"user[-_]?name|(?:site|page|blog|project|company|account)[-_]?name|my[-_]?(?:site|website|blog|page|portfolio|name)|"
    r"example|sample|demo|用戶名|使用者名稱|用户名|你的名稱|你的名字|網站名稱|网站名称|自訂名稱|自定义名称|帳號|账号)")
_SAMPLE = re.compile(
    r"(?<![a-z0-9_.@-])(?:https?://)?(?:www\.)?(?:[\[<{]?" + _PLACEHOLDER + r"[\]>}]?\.)?"
    r"(?P<domain>[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){1,4})"
    r"(?P<path>/(?:@|(?:user|u|p|s|site|page|blog)/)?[\[<{]?" + _PLACEHOLDER + r"[\]>}]?)?"
    r"(?![a-z0-9_-]|\.[a-z0-9])", re.I)
_SUB = re.compile(r"^(?:https?://)?(?:www\.)?[\[<{]?" + _PLACEHOLDER + r"[\]>}]?\.", re.I)
_USERNAME_PATH = re.compile(
    r"\b(?:url|link|address) (?:is |starts with )(?:https://)?(?:www\.)?"
    r"([a-z0-9-]+(?:\.[a-z0-9-]+){1,4})/?[,]? followed by (?:your |the )?(?:user ?name|handle)\b", re.I)


def _belongs(provider, domain):
    if not provider or not domain or domain in KNOWN:
        return False
    try:
        if normalize_domain(domain) != domain:
            return False
    except ValueError:
        return False
    if domain == provider or domain.endswith("." + provider):
        return True
    return (len(domain.split(".")) == 2 and len(provider.split(".")) == 2
            and domain.split(".")[0] == provider.split(".")[0]
            and publisher("https://" + domain + "/") == domain)


def _hosting(provider, text):
    # 有些平台會用文字明示「網址是網域後接使用者名稱」，不會列出完整網址。
    choices = {provider} if provider in _USERNAME_PATH.findall(text.lower()) else set()
    for m in _SAMPLE.finditer(text):
        if not m["path"] and not _SUB.match(m[0]):
            continue
        try:
            domain = normalize_domain(m["domain"])
        except ValueError:
            continue
        # 接受同一服務的品牌子網域，或同品牌不同後綴的明確子網域範例。
        if _belongs(provider, domain) and (not m["path"] or domain == provider or domain.endswith("." + provider)):
            choices.add(domain)
    return choices


@dataclass
class Evidence:
    provider: str
    creation: str = ""
    public: str = ""
    hosting: str = ""
    domain: str = ""
    entry_doc: str = ""
    entry: str = ""
    action: str = ""
    blocked: bool = False
    app_doc: str = ""
    signup_hint: str = ""
    support: str = ""

    def consider(self, url, title, text):
        if _REVIEW.search(title):
            return
        plain = " ".join((title + " " + text).split())
        if _NEGATIVE.search(plain):
            self.blocked = True
            return
        if not self.creation and _PRODUCT.search(plain) and _CREATE.search(plain):
            self.creation = url
        if not self.public and _PUBLIC.search(plain):
            self.public = url
        for domain in _hosting(self.provider, plain):
            if self.domain and self.domain != domain:
                self.blocked = True  # 多種範例無法判定公開網域
            self.domain, self.hosting = domain, url
        links = _links(text)
        if (urlsplit(url).hostname in ("help." + self.provider, "support." + self.provider)
                and any(href.startswith("https://app." + self.provider + "/") for _, href in links)):
            self.app_doc = url
        for action, entry in _buttons(url, links):
            if not self.entry or list(_ACTIONS).index(action) < list(_ACTIONS).index(self.action):
                self.entry, self.entry_doc, self.action = entry, url, action
        self.resolve_signup()

    def resolve_signup(self):
        # FAQ 可能位於共用子網域。只引用官網文件已連結的 app 主機，不展示 FAQ 子站，
        # 不從子站取得託管網址或權限，也不接受查詢參數、任意路徑或相對連結。
        if not self.support or not self.app_doc.startswith(self.support) or self.entry or not self.signup_hint:
            return
        if entry_url(self.app_doc, self.signup_hint) == self.signup_hint:
            self.entry, self.entry_doc, self.action = self.signup_hint, self.app_doc, "start"

    def complete(self):
        return not self.blocked and all((self.creation, self.public, self.domain, self.entry))

    def can_supplement(self):
        return (not self.blocked and not self.complete() and
                bool(self.creation or (self.domain and self.public)))


class Discovery:
    def __init__(self):
        self.providers = {}
        self.requests = 0
        self.partial = False

    def add(self, row, item, key, allowed=None):
        url = row["url"]
        provider = publisher(url)
        hint_only = False
        if not provider and allowed is not None:
            provider = publisher(url, tutorial=True)
            if not provider:
                provider = faq_owner(url)
                hint_only = True
            prior = self.providers.get(provider)
            if not prior or not prior.creation or not prior.public:
                return
        if not provider or provider in KNOWN or (allowed is not None and provider not in allowed):
            return
        parts = []
        for field in ("content", "raw_content"):
            value = item.get(field)
            if isinstance(value, str) and (not key or key not in value):
                parts.append(value[:100000])
        text = html.unescape("\n".join(parts))
        if (key and key in text) or "tvly-" in text.lower():
            return
        evidence = self.providers.setdefault(provider, Evidence(provider))
        if hint_only:
            # FAQ 須同時指向已收錄的說明中心及該中心引用的 app 主機。
            links = _links(text)
            support = {"https://help." + provider + "/", "https://support." + provider + "/"}
            endpoints = {"https://app." + provider + path for path in ("/signup", "/sign-up", "/register")}
            hubs = {href for _, href in links if href in support}
            buttons = {href for label, href in links if href in endpoints and _ACTIONS["start"][1].search(label)}
            if len(hubs) == len(buttons) == 1 and not _REVIEW.search(row["title"]):
                evidence.support = hubs.pop()
                evidence.signup_hint = buttons.pop()
                evidence.resolve_signup()
            return
        evidence.consider(url, row["title"], text)

    def supplement(self, checked=(), ranks=None):
        """同批不重複補查。優先查詢已有託管範例或較多引用的服務。"""
        def priority(ev):
            rank = (ranks or {}).get(ev.domain or ev.provider, {}).get("rank") or 1000001
            return rank, not ev.domain, not ev.entry, not ev.public
        pending = [ev for ev in self.providers.values() if ev.provider not in checked and ev.can_supplement()]
        return [ev.provider for ev in sorted(pending, key=priority)[:6]]


def site_info(row):
    """從儲存的明確證據建立入口，讀取時再次核對連結歸屬。"""
    provider = row["provider"]
    if (provider in KNOWN or not _belongs(provider, row["domain"]) or row["action"] not in _ACTIONS
            or any(publisher(row[k]) != provider for k in ("creation", "public"))
            or any(publisher(row[k], tutorial=True) != provider for k in ("hosting", "entry_doc"))
            or entry_url(row["entry_doc"], row["entry"], tutorial=True) != row["entry"]):
        return None
    refs = list(dict.fromkeys(row[k] for k in ("creation", "public", "hosting", "entry_doc")))
    label = _ACTIONS[row["action"]][0]
    if row["action"] == "start" and urlsplit(row["entry"]).path.rstrip("/") in ("/register", "/signup", "/sign-up"):
        label = "前往註冊"
    return dict(id="web:" + provider, name=provider, domain=row["domain"], guide=refs[0],
                entry=row["entry"], action=label, step="公開建頁說明與入口來自平台網頁。",
                policy="", restriction="", source=dict(url=row["entry_doc"]), evidence="discovered",
                references=refs, seen=row["fetched_at"], current=bool(row["current"]))

