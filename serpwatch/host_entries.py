"""內建平台的固定建頁方式。清單外的服務由 builder_discovery 另行判斷。"""
from dataclasses import dataclass
import re
from urllib.parse import urlsplit

from .hosts import SERVICES, match_service


@dataclass(frozen=True)
class Entry:
    url: str
    action: str
    step: str
    aliases: tuple = ()
    restriction: str = ""
    policy: str = ""


ENTRIES = {
    "sites": Entry("https://sites.google.com/new", "選擇範本", "登入後選空白或範本，發布時選「公開」。",
                   ("Google Sites", "Google 協作平台", "Google協作平台")),
    "wordpress": Entry("https://wordpress.com/start", "建立網站", "登入後建立網站，將網站隱私設為公開。"),
    "blogger": Entry("https://www.blogger.com/", "開啟後台", "登入後在左上選單選「新增網誌」。",
                     ("Blogger", "Blogspot")),
    "notion": Entry("https://app.notion.com/", "開啟工作區", "新增頁面後選「分享 → 發佈」，留意子頁權限。",
                    ("Notion Sites", "Notion 網站", "Notion 建站", "Notion 架站")),
    "wix": Entry("https://www.wix.com/website/templates", "選擇範本", "選範本後按「編輯」，登入並發布網站。"),
    "wixstudio": Entry("https://www.wix.com/studio/templates", "選擇範本", "選 Studio 範本後登入工作區編輯。", ("Wix Studio",)),
    "canva": Entry("https://www.canva.com/website-builder/templates/", "選擇範本", "套用網站範本，完成後選「發佈網站」。",
                   ("Canva Websites", "Canva 網站", "Canva 架站")),
    "carrd": Entry("https://carrd.com/build", "選擇範本", "從空白或範本開始，發布時選自有子網域。", ("Carrd",)),
    "strikingly": Entry("https://www.strikingly.com/s/", "開啟後台", "登入後從 My Sites 選 Create New Site。", ("Strikingly",)),
    "weebly": Entry("https://www.weebly.com/themes", "選擇主題", "選主題後登入，設定網站與公開網址。", ("Weebly",)),
    "tilda": Entry("https://tilda.cc/tpls/", "選擇範本", "套用範本後編輯，按 Publish 發布。", ("Tilda Publishing",)),
    "gamma": Entry("https://gamma.app/products/websites", "開始建站", "登入後在 Sites 選 Create new site。", ("Gamma Sites",),
                   "需 Pro、Ultra 或 Business 方案並手動開啟索引。",
                   "https://help.gamma.app/en/articles/11047720-what-does-indexing-mean-for-my-site"),
    "framer": Entry("https://www.framer.com/marketplace/templates/", "選擇範本", "選範本後進入編輯器，按 Publish 發布。", ("Framer",),
                    "framer.app 網址不供搜尋引擎索引。",
                    "https://www.framer.com/help/articles/how-to-self-host-using-reverse-proxy/"),
    "medium": Entry("https://medium.com/me/stories", "管理文章", "電腦登入後點 Write，發布時選公開文章。",
                    ("Medium 文章", "Medium 寫作", "Medium 部落格", "write on Medium")),
    "tumblr": Entry("https://www.tumblr.com/dashboard", "開啟後台", "啟用自訂佈景後新增頁面，允許未登入者閱讀。", ("Tumblr",)),
    "hackmd": Entry("https://hackmd.io/?nav=overview", "開啟工作區", "建立筆記後，選「分享 → 公開發表」。", ("HackMD",)),
    "vocus": Entry("https://vocus.cc/", "前往創作平台", "登入並建立沙龍後，點「創作」。", ("方格子", "vocus")),
    "portfolio": Entry("https://portfolio.adobe.com/sites", "開啟後台", "登入 Adobe 帳戶後新增作品集。", ("Adobe Portfolio",),
                       "發布需符合資格的 Creative Cloud 方案。",
                       "https://help.myportfolio.com/hc/en-us/articles/50089106293019-Create-your-Adobe-Portfolio-account"),
}


# 文字只用於辨識已知品牌，不能產生新入口或取代官方說明。
def _alias_pattern(key):
    site = SERVICES[key]
    names = {site.host.split("/")[0], site.company, *ENTRIES[key].aliases}
    return re.compile(r"(?<![a-z0-9_.-])(?:" + "|".join(map(re.escape, sorted(names)))
                      + r")(?![a-z0-9_-]|\.[a-z0-9])", re.I)


_ALIASES = {key: _alias_pattern(key) for key in ENTRIES}


def mentioned(text):
    if not isinstance(text, str):
        return set()
    found = {key for key, pattern in _ALIASES.items() if pattern.search(text[:6000])}
    if "wixstudio" not in found and re.search(r"(?<![a-z0-9_.-])Wix(?![a-z0-9_.-])", text[:6000], re.I):
        found.add("wix")
    return found


def identify(url):
    """辨識官網、指定服務的說明專區或已知的託管網址，拒絕網域後綴冒充。"""
    parts = urlsplit(url)
    name = parts.hostname.removeprefix("www.")
    if name == "support.google.com":
        return {"sites": "sites", "blogger": "blogger"}.get(parts.path.split("/")[1] if parts.path else "")
    if name == "support.wix.com":
        return "wixstudio" if "studio-editor" in parts.path else "wix"
    if name == "wix.com" and parts.path.split("/")[:2] == ["", "studio"]:
        return "wixstudio"
    if name in ("notion.so", "app.notion.com"):
        return "notion"
    for key, site in SERVICES.items():
        if name in {site.company, site.host.split("/")[0], urlsplit(site.guide).hostname.removeprefix("www.")}:
            return key
    return match_service(url) or None

