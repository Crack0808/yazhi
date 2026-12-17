"""自助建頁平台的搜尋可見度。只分析自然搜尋快照，不連線到搜尋結果中的網站。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import re
from urllib.parse import unquote, urlsplit

from .config import active_keywords
from .publish_transport import valid_result_url


@dataclass(frozen=True)
class Service:
    name: str
    host: str
    company: str
    guide: str
    note: str


SERVICES = {
    "sites": Service("Google 協作平台", "sites.google.com/view", "sites.google.com",
                     "https://support.google.com/sites/answer/6372880?hl=zh-Hant",
                     "適合說明與資源頁。發布時確認檢視權限為公開。"),
    "wordpress": Service("WordPress.com", "wordpress.com", "wordpress.com",
                         "https://wordpress.com/zh-tw/support/privacy-settings/make-your-website-public/",
                         "適合長文與常見問題。網站隱私須設為公開。"),
    "blogger": Service("Blogger", "blogspot.com", "blogger.com",
                       "https://support.google.com/blogger/answer/9691230?hl=zh-Hant",
                       "適合網誌。另需確認搜尋引擎可見性設定。"),
    "notion": Service("Notion Sites", "notion.site", "notion.com",
                      "https://www.notion.com/zh-tw/help/public-pages-and-web-publishing",
                      "適合文件與知識庫。發布前檢查子頁權限及索引設定。"),
    "wix": Service("Wix", "wixsite.com", "wix.com",
                   "https://support.wix.com/zh-hant/article/building-a-website-for-free",
                   "適合品牌網站。使用免費網址時須包含站名。"),
    "wixstudio": Service("Wix Studio", "wixstudio.io", "wixstudio.com",
                         "https://support.wix.com/zh-hant/article/studio-editor-saving-previewing-and-publishing-your-site",
                         "適合團隊製作網站。預覽與正式發布分開。"),
    "canva": Service("Canva 網站", "my.canva.site", "canva.com",
                     "https://www.canva.com/help/canva-websites/",
                     "適合視覺作品與活動頁。可發布數量依方案而定。"),
    "carrd": Service("Carrd", "carrd.co", "carrd.co",
                     "https://carrd.com/docs/sites/using-a-custom-subdomain",
                     "適合單頁介紹與作品集，使用自己的站點。"),
    "strikingly": Service("Strikingly", "mystrikingly.com", "strikingly.com",
                          "https://support.strikingly.com/hc/zh-tw/articles/215046287",
                          "適合單頁網站。自訂網域的排名需另外追蹤。"),
    "weebly": Service("Weebly", "weebly.com", "weebly.com",
                      "https://www.weebly.com/app/help/us/en/topics/use-a-free-subdomain-as-the-address-for-your-site",
                      "適合小型網站。選擇託管子網域後再發布。"),
    "tilda": Service("Tilda", "tilda.ws", "tilda.cc", "https://help.tilda.cc/published",
                     "適合單頁網站與專題。編輯後需重新發布。"),
    "gamma": Service("Gamma", "gamma.site", "gamma.app",
                     "https://help.gamma.app/en/articles/8429268-how-do-i-create-publish-a-site-in-gamma",
                     "可將簡報或文件發布至自己的公開子網域。"),
    "framer": Service("Framer", "framer.app", "framer.com",
                      "https://www.framer.com/help/articles/publishing-your-framer-website/",
                      "可公開網站，但 framer.app 網址不供搜尋引擎索引。"),
    "medium": Service("Medium", "medium.com", "medium.com",
                      "https://help.medium.com/hc/en-us/articles/225168768-Writing-and-publishing-your-first-story",
                      "適合原創文章。可追蹤個人作者頁下發布的文章。"),
    "tumblr": Service("Tumblr", "tumblr.com", "tumblr.com",
                      "https://help.tumblr.com/knowledge-base/blog-pages/",
                      "建立部落格靜態頁，須允許未登入者閱讀。"),
    "hackmd": Service("HackMD", "hackmd.io", "hackmd.io", "https://hackmd.io/how-to-share-note-tw",
                      "適合公開筆記。請使用作者帳戶下的公開筆記網址。"),
    "vocus": Service("方格子", "vocus.cc", "vocus.cc", "https://vocus.cc/help_center/dGeqqvLzzFy6BomIxfRV",
                     "適合中文文章與短文。需先建立可發布的沙龍。"),
    "portfolio": Service("Adobe Portfolio", "myportfolio.com", "portfolio.adobe.com",
                         "https://help.myportfolio.com/hc/en-us/articles/360036121374-Edit-preview-and-publish-your-site",
                         "適合作品集。發布需具備符合資格的 Creative Cloud 方案。"),
}
DAYS = (3, 7, 30)
_SUBDOMAINS = {s.host: key for key, s in SERVICES.items() if key not in {"sites", "medium", "hackmd", "vocus"}}
_RESERVED = frozenset("www support blog help docs account admin api login status forums community developer developers "
                      "en zh zh-tw zh-cn zh-hant zh-hans tw de fr es ja ko it pt ru id themes news learn app apps "
                      "store dashboard static assets mail cdn studio editor preview templates home".split())


def match_service(url):
    """限已知的作品網址形式，排除平台入口、後台、說明文件及混淆主機名稱。"""
    if not isinstance(url, str) or len(url) > 4096 or not url.isprintable() or not valid_result_url(url):
        return ""
    try:
        parts = urlsplit(url)
        name = parts.hostname or ""
        if parts.scheme not in ("http", "https") or parts.netloc.lower() not in (
                name, name + (":443" if parts.scheme == "https" else ":80")):
            return ""
    except (ValueError, UnicodeError):
        return ""
    try:
        path = unquote(parts.path, errors="strict")
    except UnicodeError:
        return ""
    segments = path.strip("/").split("/")
    if (not path.isprintable() or "//" in path or any(p in (".", "..") or (p and not p.strip()) for p in segments)
            or re.search(r"%(?:2e|2f|5c)", parts.path, re.I)):
        return ""
    if name == "sites.google.com":
        return "sites" if (len(segments) >= 2 and segments[0] == "view" and segments[1]) else ""
    if name == "my.canva.site":
        return "canva" if segments[0] else ""
    if name == "vocus.cc":
        return "vocus" if re.fullmatch(r"/(?:article|post)/[0-9a-f]{24}/?", path) else ""
    if name == "medium.com":
        return "medium" if re.fullmatch(r"/@[\w.-]+/[^/]+-[0-9a-f]{12}/?", path) else ""
    if name == "hackmd.io":
        return "hackmd" if re.fullmatch(r"/@[\w.-]+/[\w-]+/?", path) else ""
    label, _, host = name.partition(".")
    service = _SUBDOMAINS.get(host)
    if (not service or label in _RESERVED or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            or (service in ("wix", "wixstudio") and not segments[0])
            or (service == "strikingly" and len(label) < 3)):
        return ""
    return service


def selection(client, keyword, days):
    if days not in DAYS:
        raise ValueError("請選擇最近 3、7 或 30 天。")
    terms = active_keywords(client)
    if keyword and keyword not in terms:
        raise ValueError("請選擇此客戶目前監控的關鍵字。")
    return [keyword] if keyword else terms


def _time(value):
    return value.isoformat(timespec="seconds")


def report(store, cfg, client, keyword="", days=7, *, now=None):
    """同一平台在一次快照中只計一次。最新名次取各關鍵字最後一批結果，含無命中的快照。"""
    terms = selection(client, keyword, days)
    end = now or datetime.now()
    start = _time(end - timedelta(days=days))
    cid = client["id"]
    rows = {key: dict(id=key, **asdict(s), best=None, latest=None, hits=0, in_target=0,
                      last_seen="", keywords={}) for key, s in SERVICES.items()}
    snapshots, latest_times = 0, {}
    for term in terms:
        # 範圍完全由當前客戶與監控詞決定，排除示範資料、特殊區塊和未來的快照。
        runs = store.conn.execute("""SELECT id, fetched_at FROM runs WHERE client_id=? AND keyword=?
            AND provider!='demo' AND fetched_at BETWEEN ? AND ? ORDER BY fetched_at DESC, id DESC""",
            (cid, term, start, _time(end)))
        for index, run in enumerate(runs):
            if index == 0:
                latest_times[term] = run["fetched_at"]
            snapshots += 1
            observed = set()
            for item in store.conn.execute("SELECT rank,url FROM results WHERE run_id=? AND rank>0 ORDER BY rank",
                                           (run["id"],)):
                key = match_service(item["url"])
                if not key or key in observed:
                    continue
                observed.add(key)
                row = rows[key]
                position = item["rank"]
                row["hits"] += 1
                row["in_target"] += int(position <= cfg.target)
                row["best"] = min(row["best"] or position, position)
                row["last_seen"] = max(row["last_seen"], run["fetched_at"])
                evidence = row["keywords"].setdefault(term, dict(latest=None, best=position, hits=0))
                evidence["best"] = min(evidence["best"], position)
                evidence["hits"] += 1
                if index == 0:
                    evidence["latest"] = position
                    row["latest"] = min(position, row["latest"] or position)

    def ordering(row):
        # 有近期名次者優先，再比對目標範圍內的出現次數。沒有資料的服務維持目錄順序。
        return (row["latest"] is None, row["latest"] or 0, -row["in_target"], -row["hits"], row["best"] or 0)

    return dict(client=cid, keyword=keyword, days=days, target=cfg.target, terms=len(terms), snapshots=snapshots,
                latest_times=latest_times, platforms=sorted(rows.values(), key=ordering))

