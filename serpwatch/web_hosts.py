"""壓制規劃下的自助建頁平台比較、公開服務目錄與自有網址追蹤。"""
from html import escape as e
from urllib.parse import urlencode

from . import host_health, host_search, host_tavily, owned_tag_editors, search_grant, tag_catalog, tag_editors, tavily_grant
from .classify import normalize_url
from .config import active_keywords
from .host_actions import PATH, location, params
from .hosts import DAYS, match_service, report
from .publication_tags import supports_tag
from .ui import STATIC, document, icon

TITLES = {"tavily": "Tavily 找平台", "rank": "平台排名", "directory": "探索新服務", "tracked": "我的頁面"}


def _hidden(**fields):
    return "".join(f'<input type="hidden" name="{k}" value="{e(str(v))}">' for k, v in fields.items() if v is not None)


def _options(items, selected):
    return "".join(f'<option value="{e(k)}"{" selected" if k == selected else ""}>{e(v)}</option>' for k, v in items)


def _external(url, label):
    return f'<a href="{e(url)}" target="_blank" rel="noreferrer">{e(label)} {icon("up-right",14)}</a>'


def _rank(n):
    return f'<strong>#{n}</strong>' if n else '<span class="dim">未觀察到</span>'


def _date(value):
    return e(value[:16].replace("T", " ")) if value else "尚無紀錄"


def _guide(site):
    return _external(site["guide"], "官方說明")


def _connection(app, form, problem, *, tavily=False):
    grant = tavily_grant if tavily else search_grant
    provider = "Tavily" if tavily else "SerpAPI"
    field = "tavily" if tavily else "key"
    saved = grant.stored(app.cfg)
    warning = ""
    try:
        key = grant.key(app.cfg)
        ready = bool(key) and (tavily or not key.lower().startswith("tvly-"))
        if key and not ready:
            warning = "目前設定的是 Tavily 金鑰，請改到「Tavily 找平台」使用。"
    except (ValueError, OSError):
        ready = False
        warning = "本機授權無法讀取，請重新設定或移除。"
    status = ("已儲存" if saved else "已設定環境變數") if ready else "尚未設定"
    if tavily and not ready:
        status = "免金鑰模式"
    url = "https://app.tavily.com/" if tavily else "https://serpapi.com/manage-api-key"
    help_link = _external(url, f"取得 {provider} 金鑰")
    hint = "金鑰選填。設定後會使用帳戶點數，驗證只查詢帳戶用量。" if tavily else "更新 Google 名次才需要 SerpAPI。搜尋建頁服務請用「Tavily 找平台」。"
    remove = (form("remove_"+field) + f'<button data-confirm="移除這部電腦上各客戶共用的 {provider} 金鑰？">移除本機金鑰</button></form>') if saved else ""
    return ready, (
        f'<details class="host-connection"{" open" if warning or problem or (not ready and not tavily) else ""}><summary>'
        f'{icon("link",16)} {provider} 連線 <span>{status}</span>{icon("down",16)}</summary>'
        f'<p>{help_link}　{hint}</p>'
        + (f'<p class="host-error">{e(warning)}</p>' if warning else "")
        + '<div class="key-line">' + form("save_"+field)
        + f'<input type="password" aria-label="{provider} 金鑰" name="api_key" placeholder="在本機貼上 {provider} 金鑰" '
          'autocomplete="new-password" maxlength="256" required><button>驗證並儲存</button></form>'
        + remove + '</div><p>驗證不會執行搜尋。金鑰存放於本機私人目錄，未另行加密，所有客戶共用。</p></details>')


def _metric(item):
    if not item["rank"]:
        return '<td class="dim">無資料</td><td class="dim">—</td>'
    return f'<td><strong>#{item["rank"]:,}</strong></td><td>{item["subnets"]:,}</td>'


def _entry_row(site, domain, details, links, action, *, footer=""):
    note = f'<small class="entry-warning">{e(site["reason"])}</small>' if site["reason"] else ""
    rank = f'#{site["rank"]:,}' if site["rank"] else "無資料"
    subnets = f'{site["subnets"]:,} 個引用子網' if site["subnets"] else "引用子網未知"
    host = f'<small>{e(domain)}</small>' if domain != site["name"] else ""
    more = f'<small>{links}</small>' if links else ""
    button = (f'<a class="btn entry-go" href="{e(site["entry"])}" target="_blank" rel="noopener noreferrer" '
              f'aria-label="{e(site["name"])} · {e(action)}">{e(action)} {icon("up-right",15)}</a>') if site["entry"] else ""
    return (
        f'<li><div class="entry-name"><b>{e(site["name"])}</b>{host}</div>'
        f'<div class="entry-rank"><b>{rank}</b><small>{subnets}</small></div>'
        f'<div class="entry-how">{details}{note}{more}</div>{button}{footer}</li>')


def _entry_rows(sites):
    rows = []
    for site in sites:
        source = site["source"]
        evidence = ""
        if site["evidence"] == "discovered":
            evidence = " ".join(_external(url, "其他依據") for url in site["references"][1:])
        elif source:
            label = "來源提及" if site["evidence"] == "mention" else "搜尋來源"
            evidence = _external(source["url"], label)
        policy = _external(site["policy"], "方案與索引限制") if site["policy"] else ""
        domain = site["domain"]
        details = e(site["step"])
        if site["evidence"] == "discovered":
            domain = "託管網域 " + domain
            details = f'<span class="entry-url">{e(site["entry"])}</span> <small>辨識時間 {_date(site["seen"])}</small>'
        rows.append(_entry_row(site, domain, details, f'{_guide(site)} {policy} {evidence}', site["action"]))
    return f'<ul class="entry-list">{"".join(rows)}</ul>'


def _tag_rows(sites):
    rows = []
    labels = {"page": "標籤頁", "feed": "標籤動態", "related": "相關作品", "search": "全站標籤搜尋"}
    for site in sites:
        guide = _external(site["guide"], "公開彙整說明") if site["guide"] != site["entry"] else ""
        if not site["current"]:
            guide += f' 上次搜尋時間 {_date(site["seen"])}'
        kind = labels.get(site.get("kind"), "作者標籤")
        details = f'<b>{kind}</b>　{e(site["step"])}'
        rows.append(_entry_row(site, site["domain"], details, guide, "操作說明"))
    return f'<ul class="entry-list">{"".join(rows)}</ul>'


def _fold(title, count, body, *, expanded=False):
    return (f'<details class="card entry-fold"{" open" if expanded else ""}><summary>{e(title)} · {count}{icon("down",16)}</summary>'
            f'{body}</details>') if count else ""


def _round_report(data):
    rounds = data.get("rounds", [])
    if not rounds:
        return ""
    status = {"failed": "查詢失敗", "partial": "補查未完成", "empty": "無可用來源"}
    rows = []
    for item in rounds:
        outcome = status.get(item["status"], "含補查" if item["supplement"] else "已完成")
        warning = ' class="entry-warning"' if item["status"] in ("failed", "partial") else ""
        stats = (f'主查 {item["results"]} 筆 · 新增 {item["added"]} 個來源網域'
                 if item["status"] != "failed" else "未取得結果")
        rows.append(f'<li><b>第 {item["number"]} 輪</b><span>{e(item["query"])}</span>'
                    f'<small>{stats}</small><span{warning}>{outcome}</span></li>')
    return (f'<details class="round-report"><summary>查看每輪關鍵詞與結果{icon("down",16)}</summary>'
            f'<ol>{"".join(rows)}</ol></details>')


def _batch_summary(data):
    reports = data.get("rounds", [])
    completed = sum(r["status"] != "failed" for r in reports)
    progress = f'主查完成 {completed} / {data["planned"]} 輪 · ' if reports else ""
    return (f'{_date(data["updated"])} · {progress}{data["scan"]["requests"]} 次查詢 · '
            f'{data["sources"]} 個來源網域')


def _tag_guides(data):
    selected = data["shortlist"]
    pages = [s for s in selected if s["kind"] == "page"]
    related = [s for s in selected if s["kind"] != "page"]
    matches = data["matches"]
    scan = data["scan"]
    searched = bool(data["updated"] or scan["requests"])
    summary = f'{_batch_summary(data)} · {len(matches)} 個平台有官方說明' if searched else ""
    if not searched:
        message = "尚未搜尋。選擇輪數後，按上方搜尋按鈕查找官方標籤說明。"
    elif not matches:
        message = "這批來源沒有足夠的官方說明可同時確認如何加上標籤，以及平台如何公開彙整同一標籤的內容。"
    elif not data["reference"]["updated"]:
        message = "尚無外鏈資料。按下方「更新外鏈資料」即可套用門檻，無須重新搜尋。"
    else:
        message = "沒有平台符合目前的排名門檻。可調整門檻或展開下方清單查看原因。"
    if related and not pages:
        message = "這批官方說明未明確提到獨立標籤頁。其他標籤功能另列於下方。"
    content = _tag_rows(pages) if pages else f'<p class="empty">{message}</p>'
    partial = '<p class="entry-warning">部分查詢未完成，已保留本批取得的結果。</p>' if scan["partial"] else ""
    result = (f'<section class="card entry-main"><div class="host-head"><h2>官方明列的標籤頁 · {len(pages)}</h2>'
              f'<small>{summary}</small></div>{partial}'
              f'<p class="host-note">依平台主網域的 Majestic Million 外鏈排名篩選前 {data["top"]:,} 名。'
              f'此排名不代表標籤頁的搜尋名次，也無法保證收錄。</p>{content}{_round_report(data)}</section>')
    result += _fold("其他公開標籤功能", len(related), _tag_rows(related), expanded=True)
    previous = [s for s in data["history"] if s["qualified"]]
    excluded = [s for s in matches + data["history"] if not s["qualified"]]
    result += _fold("先前找到且符合門檻的官方標籤說明", len(previous), _tag_rows(previous), expanded=True)
    result += _fold("未達門檻或缺少主網域外鏈資料", len(excluded), _tag_rows(excluded))
    return result


_TAG_CHANNELS = {
    "vocus.cc": ("vocus", "為自己的方格子文章加入關鍵字"),
    "instagram.com": ("instagram", "在自己的 Instagram 圖片說明加上主題標籤"),
}


def _tag_channel(cid, accounts, platform, description):
    def link(**params):
        return e("/accounts?" + urlencode(dict(client=cid, **params)))

    def name(account):
        return e(" · ".join(filter(None, (account["alias"], account["salon"]))))

    linked = [a for a in accounts if a["platform"] == platform]
    ready = [a for a in linked if supports_tag(a) and a["state"] == "connected"
             and not a["pending_task"] and a["identity"] and a["id"] > 0]
    manage = f'<a href="{link()}">管理帳號</a>' if linked else ""
    add = link(new=1, platform=platform)
    if not ready:
        status = "請先連結此客戶的媒體帳號。"
        if any(a["pending_task"] for a in linked):
            status = "有文章等待確認，請至媒體帳號核對結果。"
        elif linked:
            status = "請至媒體帳號完成登入或新增帳號。"
        compose = f'<a class="btn primary" href="{add}">{icon("link",15)}新增並登入</a>'
    else:
        manage += f'<a href="{add}">新增並登入</a>'
        if len(ready) == 1:
            status = f'發布帳號　{name(ready[0])}'
            compose = (f'<a class="btn primary" href="{link(write=ready[0]["id"])}">'
                       f'{icon("edit",15)}撰寫並帶標籤</a>')
        else:
            status = f'已連結 {len(ready)} 個可用帳號，請選擇這次的發布帳號。'
            choices = "".join(f'<a href="{link(write=a["id"])}">{name(a)}{icon("chevron",14)}</a>' for a in ready)
            compose = (f'<details class="pop pick"><summary>撰寫並帶標籤{icon("down",15)}</summary>'
                       f'<div class="popup">{choices}</div></details>')
    return (f'<div class="tag-channel"><div><b>{description}</b><small>{status}</small></div>'
            f'{manage}{compose}</div>')


def _author_rows(sites, *, channels=None):
    rows = []
    sitewide = channels is not None
    labels = (("guide", "加標籤說明"), ("archive", "跨作者標籤頁")) if sitewide else (
        ("guide", "新增標籤"), ("archive", "標籤頁規則"), ("editor_guide", "寫作入口"))
    for site in sites:
        links = {}
        for key, label in labels:
            links.setdefault(site[key], label)
        docs = " ".join(_external(url, "官方說明" if len(links) == 1 else label) for url, label in links.items())
        source = "官方資料配對" if site["evidence"] == "official_match" else "文件自動辨識"
        if sitewide:
            source += " · 本批找到" if site["current"] else " · 先前找到"
        if not site["current"]:
            source += " · " + _date(site["seen"])
        footer = channels.get(site["domain"], "") if sitewide else ""
        rows.append(_entry_row(site, site["domain"], e(site["step"]), f"{docs} {source}", site["action"], footer=footer))
    return f'<ul class="entry-list">{"".join(rows)}</ul>'


def _sitewide_groups(sites, channels):
    groups = []
    for has_entry, label in ((True, "可開啟創作工具"), (False, "僅有官方說明")):
        group = [s for s in sites if bool(s["entry"]) == has_entry]
        if group:
            groups.append(f'<h3 class="sitewide-heading">{label} · {len(group)}</h3>{_author_rows(group, channels=channels)}')
    return "".join(groups)


def _sitewide(data, app, cid):
    # 搜尋快照由所有客戶共用。只在顯示頁面時，將已核實的平台與本客戶的帳號配對。
    verified = {s["domain"] for s in data["matches"] + data["history"]
                if s["evidence"] == "official_match" and s["entry"] and s["domain"] in _TAG_CHANNELS}
    accounts = app.accounts.list(cid) if verified else []
    channels = {domain: _tag_channel(cid, accounts, *_TAG_CHANNELS[domain]) for domain in verified}
    pinned = "".join(
        f'<aside class="card host-retained"><div><h2>固定參考 · {e(site["name"])}</h2>'
        f'<small>僅供瀏覽，不計入搜尋結果</small></div><p>{e(site["step"])} '
        f'{_external(site["rules"], "引言來源規定")} '
        f'{_external(site["guide"], "社群規範")}</p>{_external(site["entry"], site["action"])}</aside>'
        for site in data["retained"])
    current = data["shortlist"]
    past = [s for s in data["history"] if s["qualified"]]
    selected = sorted(current + past, key=lambda site: (site["rank"], site["name"]))
    searched = data["updated"] or data["scan"]["requests"]
    summary = _batch_summary(data) if searched else "尚未搜尋"
    if selected:
        body = (f'<p class="host-meta">本批符合門檻 {len(current)} 個 · 先前找到 {len(past)} 個</p>'
                + _sitewide_groups(selected, channels))
    elif not searched:
        body = '<p class="empty">搜尋官方說明後，符合條件的平台會列在這裡。</p>'
    elif not data["matches"]:
        body = '<p class="empty">本批官方文件無法同時確認作者能加標籤，以及公開標籤頁會彙整不同作者的作品。</p>'
    elif not data["reference"]["updated"]:
        body = '<p class="empty">尚無外鏈資料。可先查閱下方清單，再按「更新外鏈資料」套用門檻，無須重新搜尋。</p>'
    else:
        body = '<p class="empty">本批沒有平台符合排名門檻。可調整門檻或展開下方清單查看原因。</p>'
    partial = '<p class="entry-warning">部分查詢未完成，已保留取得的結果。</p>' if data["scan"]["partial"] else ""
    result = (f'<section class="card entry-main"><div class="host-head"><h2>全站公開標籤 · {len(selected)}</h2>'
              f'<small>{summary}</small></div>{partial}<p class="host-note">'
              f'依平台主網域的 Majestic Million 外鏈排名篩選前 {data["top"]:,} 名。'
              f'平台可能要求登入或限制瀏覽範圍。新增標籤不保證會產生新的公開頁面。</p>{body}{_round_report(data)}</section>')
    excluded = [s for s in data["matches"] + data["history"] if not s["qualified"]]
    result += _fold("未達門檻或缺少外鏈資料", len(excluded), _sitewide_groups(excluded, channels),
                    expanded=len(excluded) <= 3 or not data["reference"]["updated"])
    return pinned + result


def _author_tools(conn, client, term):
    cid = client["id"]
    sites = owned_tag_editors.sites(conn, cid)
    keywords = active_keywords(client)
    selection = ""
    if keywords:
        options = "".join(f'<option value="{e(k)}"></option>' for k in keywords)
        selection = (f'<div class="author-keyword"><label for="author-keyword">作品關鍵字</label>'
                     f'<input id="author-keyword" list="author-words" value="{e(term)}" autocomplete="off" '
                     f'placeholder="選擇與作品相關的關鍵字"><datalist id="author-words">{options}</datalist>'
                     '<button type="button" data-copy="author-keyword">複製</button>'
                     '<small>貼到自己文章的標籤欄，只在本機選取。</small></div>')
    link = e("/domains?" + urlencode({"client": cid, "tab": "sites"}))
    rows = "".join(f'<li><b>{e(site["name"])}</b>{_external(site["editor"], "新增文章")}'
                   f'{_external(site["manage"], "管理標籤")}</li>' for site in sites)
    owned = (f'<ul class="author-sites">{rows}</ul>' if sites else
             '<p class="host-note">此客戶尚未連結自架網站。連結後可直接進入該站的文章編輯器和標籤管理頁。</p>')
    return (selection, f'<section class="card entry-main"><div class="host-head"><h2>自架 WordPress · {len(sites)}</h2>'
            f'<a href="{link}">{"管理網站" if sites else "連結 WordPress"}</a></div>{owned}</section>')


def _authors(data, conn, client, term):
    selection, owned = _author_tools(conn, client, term)
    selected = data["shortlist"]
    matched = sum(s["evidence"] == "official_match" for s in data["matches"])
    summary = _batch_summary(data) if data["updated"] else "尚未搜尋"
    if selected:
        body = _author_rows(selected)
    elif not data["updated"]:
        body = '<p class="empty">搜尋官方文件後，符合條件的編輯入口會列在這裡。</p>'
    elif not data["matches"]:
        body = '<p class="empty">本批沒有足夠的官方資料可確認作者權限、公開標籤頁和編輯入口。</p>'
    else:
        body = '<p class="empty">本批沒有符合排名門檻的入口。可展開下方清單查看原因。</p>'
    partial = '<p class="entry-warning">部分查詢未完成，已保留取得的結果。</p>' if data["scan"]["partial"] else ""
    details = (f'本批有 {matched} 個網域配對到已核對的官方資料，另從文件自動辨識出 {len(data["matches"])-matched} 個入口。'
               if data["updated"] else "")
    result = (f'<section class="card entry-main"><div class="host-head"><h2>可新增標籤並產生站內標籤頁 · {len(selected)}</h2>'
              f'<small>{summary}</small></div>{partial}<p class="host-note">{details}'
              f'外鏈排名採平台主網域前 {data["top"]:,} 名。請確認自己的網站和文章都允許公開瀏覽。</p>'
              f'{selection}{body}{_round_report(data)}</section>')
    past = [s for s in data["history"] if s["qualified"]]
    others = [s for s in data["matches"] + data["history"] if not s["qualified"]]
    result += _fold("先前找到的編輯入口", len(past), _author_rows(past), expanded=True)
    result += _fold("未達門檻或缺少外鏈資料", len(others), _author_rows(others), expanded=not data["reference"]["updated"])
    result += owned
    # 目錄僅證明可以瀏覽。只在已查核此作品類型的操作說明時提供額外連結。
    if any(s["domain"] == "flickr.com" for s in tag_catalog.sites(conn)):
        result += ('<section class="card entry-main"><div class="host-head"><h2>可替照片加標籤</h2>'
                   f'{_external(tag_editors.FLICKR_UPLOAD, "上傳 Flickr 照片")}</div>'
                   '<p class="host-note">先前目錄中的 Flickr 可替自己的照片加標籤。開啟相片，點 Add tags，輸入符合照片的詞並按 Enter。'
                   '無法確認每個新詞都會產生公開頁，未列入上方清單。'
                   f'{_external(tag_editors.FLICKR_GUIDE, "相片標籤說明")}</p></section>')
    return result


def _catalog_rows(sites):
    rows = []
    for site in sites:
        details = f'<b>{e(site["title"])}</b><span class="entry-url">{e(site["entry"])}</span>'
        seen = "" if site["current"] else f'上次搜尋時間 {_date(site["seen"])}'
        rows.append(_entry_row(site, site["domain"], details, seen, "開啟目錄"))
    return f'<ul class="entry-list catalog-list">{"".join(rows)}</ul>'


def _catalog_fold(title, sites, *, expanded=False):
    groups = []
    for kind, label in (("tags", "標籤目錄"), ("topics", "主題目錄")):
        group = [s for s in sites if s["kind"] == kind]
        if group:
            groups.append(f'<h3 class="catalog-heading">{label} · {len(group)}</h3>{_catalog_rows(group)}')
    return _fold(title, len(sites), "".join(groups), expanded=expanded)


def _catalog(data):
    tags = [s for s in data["shortlist"] if s["kind"] == "tags"]
    topics = [s for s in data["shortlist"] if s["kind"] == "topics"]
    excluded = [s for s in data["matches"] if not s["qualified"]]
    previous = [s for s in data["history"] if s["qualified"]]
    previous_excluded = [s for s in data["history"] if not s["qualified"]]
    searched = bool(data["updated"] or data["scan"]["requests"])
    summary = f'{_batch_summary(data)} · 辨識出 {len(data["matches"])} 個目錄' if searched else ""
    if not searched:
        message = "尚未搜尋。選擇輪數後，按上方按鈕搜尋公開目錄。"
    elif not data["matches"]:
        message = "本批沒有找到列出多個標籤或主題的公開目錄首頁。"
    elif not data["reference"]["updated"]:
        message = "尚無外鏈資料。可先瀏覽下方目錄，或按「更新外鏈資料」套用門檻，無須重新搜尋。"
    elif topics:
        message = "本批沒有符合門檻的標籤目錄。符合門檻的主題目錄另列於下方。"
    else:
        message = "本批沒有目錄符合目前的排名門檻。可調整門檻或展開下方清單查看原因。"
    partial = '<p class="entry-warning">部分查詢未完成，已保留本批取得的結果。</p>' if data["scan"]["partial"] else ""
    content = _catalog_rows(tags) if tags else f'<p class="empty">{message}</p>'
    result = (f'<section class="card entry-main"><div class="host-head"><h2>公開標籤目錄 · {len(tags)}</h2>'
              f'<small>{summary}</small></div>{partial}'
              f'<p class="host-note">依目錄所在網域的 Majestic Million 外鏈排名篩選前 {data["top"]:,} 名。'
              f'依 Tavily 提供的標籤清單、標籤雲或站內導覽辨識。搜尋時不會即時連線到各站。</p>{content}{_round_report(data)}</section>')
    if topics:
        result += (f'<section class="card entry-main"><div class="host-head"><h2>公開主題目錄 · {len(topics)}</h2></div>'
                   f'{_catalog_rows(topics)}</section>')
    result += _catalog_fold("本批未達門檻或缺少外鏈資料", excluded, expanded=not data["reference"]["updated"])
    result += _catalog_fold("先前找到且符合門檻的目錄", previous, expanded=True)
    result += _catalog_fold("先前未達門檻或缺少外鏈資料", previous_excluded)
    return result


def _shortlist(data):
    searched = bool(data["updated"])
    ref = data["reference"]
    selected = [s for s in data["shortlist"] if s["evidence"] != "discovered"]
    pool = [s for s in data["matches"] if s["evidence"] != "discovered"] if searched else data["other"]
    title = "搜尋符合條件的建頁入口" if searched else "內建建頁入口"
    if searched:
        detail = (f'搜尋找到的公開建頁平台 · {len(pool)}　'
                  f'{data["sources"]} 個來源網域 · {_date(data["updated"])}')
    else:
        detail = "這個主題尚未搜尋，先從已核對的平台篩選。"
    if not ref["updated"]:
        message = "尚無外鏈資料。請按下方「更新外鏈資料」再篩選，無須重新搜尋。"
    elif not pool:
        message = "本次搜尋沒有辨識到已核對的平台。可切換主題或展開下方的內建入口。"
    else:
        message = "沒有符合目前門檻的平台。可放寬外鏈排名或展開下方清單查看原因。"
    content = _entry_rows(selected) if selected else f'<p class="empty">{message}</p>'
    known = (f'<section class="card entry-main"><div class="host-head"><h2>{title} · {len(selected)}</h2>'
              f'<small>{detail}</small></div><p class="host-note">已核對公開建頁方式，託管網域外鏈排名前 {data["top"]:,} 名。'
              f'請以自己的帳戶登入，依平台規定發布。外鏈排名無法保證 Google 收錄或名次。</p>{content}</section>')
    result = ""
    if searched:
        fresh, scan = data["new_platforms"], data["scan"]
        eligible = sum(x["evidence"] == "discovered" for x in data["matches"])
        if not scan["requests"]:
            detail = "這是先前版本的搜尋快照。請重新探索新平台。"
        else:
            detail = f'{_batch_summary(data)} · 分析 {scan["reviewed"]} 個候選網域 · {eligible} 個有建頁入口'
        if not ref["updated"]:
            reason = "請按「更新外鏈資料」載入榜單，已有的搜尋結果會自動套用。"
        elif eligible:
            reason = "找到公開建頁入口，但託管網域未達門檻或缺少外鏈資料。可以直接調整門檻。"
        else:
            reason = "這次沒有足夠資料確認新平台的公開建頁方式、託管網址和入口。已自動略過，可切換其他主題。"
        partial = '<p class="entry-warning">部分查詢未完成，已保留本批取得的結果。</p>' if scan["partial"] else ""
        content = _entry_rows(fresh) if fresh else f'<p class="empty">{reason}</p>'
        result += (f'<section class="card entry-new"><div class="host-head"><h2>新平台建頁入口 · {len(fresh)}</h2>'
                   f'<small>{detail}</small></div>{partial}<p class="host-note">依平台公開文件自動判斷，託管網域外鏈排名前 {data["top"]:,} 名。'
                   f'未實測帳戶權限，無法保證 Google 收錄。</p>{content}{_round_report(data)}</section>')
    previous = [s for s in data["history"] if s["qualified"]]
    result += _fold("先前找到且符合門檻的新平台", len(previous), _entry_rows(previous), expanded=True)
    result += _fold("搜尋提及的內建平台", len(pool), known) if searched else known
    extra = [s for s in data["other"] if s["qualified"]] if searched else []
    result += _fold("其他符合門檻的內建入口", len(extra), _entry_rows(extra))
    excluded = [s for s in data["matches"] + data["other"] if not s["qualified"]]
    result += _fold("有限制、未達門檻或缺少外鏈資料", len(excluded), _entry_rows(excluded))
    if data["candidates"]:
        rows = []
        for item in data["candidates"]:
            score = f'{item["score"]:.2f}' if item["score"] is not None else "—"
            rows.append(f'<tr><td><b>{e(item["domain"])}</b><small>{e(item["title"])}</small></td>'
                        f'<td>{score}</td>{_metric(item)}<td>{_external(item["url"], "查閱來源")}</td></tr>')
        body = ('<p class="host-meta">已自動略過這些來源。平台證據不完整、入口不明或含有限制時，不會列入新平台清單。</p>'
                '<div class="table-wrap"><table class="source-table"><thead><tr><th>來源網域與標題</th>'
                '<th>相關性</th><th>來源外鏈排名</th><th>引用子網數</th><th>原文</th></tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table></div>')
        result += _fold("待核實的搜尋來源", len(rows), body)
    return result


def _tavily(app, client, term, days, form, q, error, data):
    topic, top, ref = data["topic"], data["top"], data["reference"]
    tags = topic == host_tavily.TAGS
    catalog = topic == host_tavily.CATALOG
    authors = topic == host_tavily.AUTHORS
    sitewide = topic == host_tavily.SITEWIDE
    basic_only = tags or catalog or authors or sitewide
    per_round = 1 if basic_only else 2

    def scoped(action):
        return form(action) + _hidden(topic=topic, top=top)

    default = 1 if catalog or authors else 3
    if not (catalog or authors or sitewide) and data.get("rounds"):
        default = data["planned"]
    count = q.get("rounds", str(default))
    if count not in {str(n) for n in host_tavily.ROUND_OPTIONS}:
        count = str(default)

    def rounds(label="搜尋輪數", *, free=False):
        unit = "次" if free else "點"
        options = _options([(str(n), f"{n} 輪 · 最多 {per_round*n} {unit}") for n in host_tavily.ROUND_OPTIONS], count)
        return f'<label>{label}<select name="rounds">{options}</select></label>'

    def mode(key, label, active):
        url = location(client["id"], None if key == host_tavily.SITEWIDE else term, days, "tavily", topic=key, top=top)
        if key == topic:
            url += f"&rounds={count}"
        state = ' class="on" aria-current="page"' if active else ""
        return f'<a href="{e(url)}"{state}>{e(label)}</a>'

    modes = ('<nav class="filters host-modes" aria-label="Tavily 搜尋類別">'
             + mode(host_tavily.SITEWIDE, host_tavily.TOPICS[host_tavily.SITEWIDE][0], sitewide)
             + mode(host_tavily.AUTHORS, host_tavily.TOPICS[host_tavily.AUTHORS][0], authors)
             + mode(host_tavily.CATALOG, host_tavily.TOPICS[host_tavily.CATALOG][0], catalog)
             + mode(host_tavily.TAGS, host_tavily.TOPICS[host_tavily.TAGS][0], tags)
             + mode(host_tavily.MIXED if basic_only else topic, "建頁平台", not basic_only) + '</nav>')
    ready, connection = _connection(app, scoped, error and q.get("action") == "save_tavily", tavily=True)
    choices = _options([(k, label) for k, (label, _) in host_tavily.TOPICS.items()], topic)
    limits = _options([(str(n), f"前 {n:,} 名") for n in host_tavily.RANK_LIMITS], str(top))
    filters = _hidden(client=client["id"], days=days, keyword=term, tab="tavily")
    cached = host_tavily.recent(app.store, topic)
    subject = host_tavily.TOPICS[topic][0]
    if sitewide:
        paid_label, free_label, once_label = "搜尋全站公開標籤", "免金鑰搜尋全站標籤", "使用金鑰搜尋全站標籤"
        description = ("查找官方文件，確認作者可為自己的作品加上相關標籤，且全站標籤頁能彙整不同作者的公開作品。"
                       "排除只彙整個人部落格文章的標籤頁。每輪 1 次 Basic 查詢，不補查。")
        privacy = ("Tavily 僅接收預設查詢與要排除的公開網域。所有客戶共用搜尋結果，媒體帳號依客戶分開顯示。"
                   "搜尋不會發布內容或提交標籤。")
        results = _sitewide(data, app, client["id"])
    elif authors:
        paid_label, free_label, once_label = "搜尋編輯入口", "免金鑰搜尋入口", "使用金鑰搜尋入口"
        description = ("篩選允許作者自訂標籤、提供站內標籤頁和編輯入口的寫作平台。"
                       "登入後在自己的作品上加標籤，是否公開取決於網站及文章權限。")
        privacy = "僅送預設的寫作功能查詢與排除網域。每輪 1 次 Basic 查詢，不補查。"
        results = _authors(data, app.store.conn, client, term)
    elif catalog:
        paid_label, free_label, once_label = "搜尋公開目錄", "免金鑰搜尋目錄", "使用金鑰搜尋目錄"
        description = ("只收錄網站官方編排、列有多個標籤或主題的公開目錄首頁。按「開啟目錄」可前往閱讀。"
                       "每輪 1 次 Basic 查詢，不補查。")
        privacy = "Tavily 接收預設的目錄查詢與要排除的公開網域，結果由本機所有客戶共用。"
        editor_url = location(client["id"], term, days, "tavily", topic=host_tavily.AUTHORS, top=top)
        results = (f'<p class="author-jump">目錄提供瀏覽。要在自己的作品加入關鍵字，'
                   f'<a href="{e(editor_url)}">前往「作品加標籤」</a>。</p>') + _catalog(data)
    elif tags:
        paid_label, free_label, once_label = "搜尋官方說明", "免金鑰搜尋", "使用金鑰搜尋"
        description = ("只列官方教學，說明如何為自己的公開內容加上相關標籤，以及平台如何公開彙整同一標籤的內容。"
                       "每輪 1 次 Basic 查詢，不補查。")
        privacy = "Tavily 接收預設的標籤教學查詢與要排除的公開平台網域，結果由本機所有客戶共用。"
        results = _tag_guides(data)
    else:
        paid_label, free_label, once_label = "探索新平台", "免金鑰探索", "使用金鑰探索"
        description = ("多輪搜尋會自動更換關鍵詞、合併重複來源並核對官方入口。"
                       "選「跨主題探索」跑 5 輪，涵蓋中英文建站、部落格、作品集與個人介紹頁。")
        privacy = "Tavily 接收搜尋主題與待補查的公開平台網域，結果由本機所有客戶共用。"
        results = _shortlist(data)
    budget = "每輪 1 次 Basic 查詢，最多 1 點，不補查。" if basic_only else "每輪含補查合計最多 2 點。"
    if ready:
        method, label = "tavily_search", paid_label
        confirmation = f"使用 Tavily 帳戶點數探索「{subject}」？{budget}"
        hint = "搜尋時使用 Tavily 帳戶點數。切換主題與調整排名門檻不扣點。"
    else:
        method, label = "tavily_keyless", free_label
        confirmation = f"使用 Tavily 免金鑰模式探索「{subject}」？不會使用帳戶點數。"
        confirmation += "每輪 1 次 Basic 查詢，不補查。" if basic_only else "每輪含補查合計最多 2 次。"
        hint = "免金鑰模式有查詢次數限制。達上限會停止，不會自動扣點。"
    disabled = " disabled" if cached else ""
    action = (f'{scoped(method)}{rounds(free=not ready)}<button class="primary" data-confirm="{e(confirmation)}"'
              f'{disabled}>{icon("search",16)}{label}</button></form>')
    once = (f'<details class="host-connection host-once"{" open" if error and q.get("action") == "tavily_once" else ""}>'
            f'<summary>{icon("clock",16)} 僅本次使用金鑰 <span>工作台不儲存</span>{icon("down",16)}</summary>'
            f'{scoped("tavily_once")}<label>本次 Tavily 金鑰<input type="password" name="api_key" '
            f'placeholder="輸入 Tavily 金鑰" autocomplete="off" maxlength="256" required{disabled}></label>'
            f'{rounds("本次輪數")}<button data-confirm="僅本批使用輸入的 Tavily 金鑰探索「{e(subject)}」？{budget}金鑰不會儲存。"'
            f'{disabled}>{once_label}</button></form></details>')
    if cached:
        hint = "沿用 5 分鐘內的結果。稍後重新整理即可再次搜尋。"
    result = (f'<section class="card entry-controls">{modes}<p class="host-meta">{description}</p>'
              f'<div class="host-controls"><form action="{PATH}" method="get" class="topic-select">'
              f'{filters}<label>搜尋主題<select name="topic">{choices}</select></label>'
              f'<label>外鏈排名門檻<select name="top">{limits}</select></label><button>套用</button></form>'
              f'<div class="host-run">{action}</div></div><small class="host-status" role="status">{hint}</small>'
              f'<div class="host-methods">{once}{connection}</div></section>')
    info = (_external(ref["url"], ref["name"]) + ' · ' + _external(ref["license"], "CC BY 3.0"))
    reference = (f'<div class="host-ref"><div><p class="host-note">{info}　更新時間 {_date(ref["updated"])}</p>'
                 f'<p class="host-note">依引用子網數排名。{privacy}</p></div>'
                 f'{scoped("majestic")}<button data-confirm="下載約 80 MB 的 Majestic Million 公開榜單並更新本機資料？">'
                 f'{icon("refresh",15)}更新外鏈資料</button></form></div>')
    return result + results + reference


def _platforms(app, client, term, days, form, problem):
    data = report(app.store, app.cfg, client, term, days)
    ready, connection = _connection(app, form, problem)
    available = [r for r in data["platforms"] if not r["hits"]]
    hits = [r for r in data["platforms"] if r["hits"]]
    times = data["latest_times"]
    estimate = (app.cfg.depth + 9) // 10 + int(bool(app.cfg.settings["autocomplete"]))
    if not data["terms"]:
        hint = '<a href="/clients?' + e(urlencode({"client":client["id"]})) + '">先加入監控關鍵字</a>'
    elif not term:
        hint = "選擇單一關鍵字後可更新排名。"
    elif not ready:
        hint = "連結 SerpAPI 後可更新排名。"
    else:
        hint = f"每次最多送出 {estimate} 筆搜尋請求，5 分鐘內會沿用快照。"
    refresh = (form("refresh") +
               f'<button class="primary" data-confirm="將「{e(term)}」送交 SerpAPI 查詢，最多送出 {estimate} 筆請求，並寫入監控快照。繼續嗎？"'
               f'{"" if ready and term else " disabled"}>{icon("refresh",16)}更新 Google 排名</button></form>')
    inputs = (_hidden(client=client["id"], tab="rank") +
              '<label>監控關鍵字<select name="keyword"><option value="">全部關鍵字</option>'
              + _options([(k,k) for k in active_keywords(client)], term) + '</select></label>'
              + '<label>期間<select name="days">' + _options([(str(d),f"近 {d} 天") for d in DAYS], str(days))
              + '</select></label><button>套用</button>')
    result = (
        f'<section class="card"><div class="host-controls"><form action="{PATH}" method="get" class="host-filters">'
        f'{inputs}</form><div class="host-refresh">{refresh}<small>{hint}</small></div></div>{connection}</section>')
    jump = e(location(client["id"], term, days, "directory"))
    if not data["snapshots"]:
        result += (f'<p class="host-info">{icon("chart",18)}近 {days} 天沒有實際搜尋快照，已排除示範資料。'
                   f'可以先看下方的建頁說明，或<a href="{jump}">探索其他建站工具</a>。</p>')
    else:
        rows = []
        for r in hits:
            breakdown = "".join(
                f'<tr><td>{e(k)}</td><td>{_rank(s["latest"])}</td><td>#{s["best"]}</td>'
                f'<td>{s["hits"]}</td><td>{_date(times[k])}</td></tr>' for k,s in r["keywords"].items())
            rows.append(
                f'<tr><td><b>{e(r["name"])}</b><small>{e(r["host"])}</small></td><td>{_rank(r["latest"])}</td>'
                f'<td>#{r["best"]}</td><td>{r["in_target"]} / {data["snapshots"]}</td>'
                f'<td>{_date(r["last_seen"])}</td><td>{_guide(r)}</td></tr>'
                '<tr class="evidence"><td colspan="6"><details>'
                f'<summary>查看 {len(r["keywords"])} 個曾上榜的關鍵字</summary>'
                '<table><thead><tr><th>關鍵字</th><th>最新名次</th><th>期間最佳</th><th>出現次數</th>'
                f'<th>最新快照</th></tr></thead><tbody>{breakdown}</tbody></table></details></td></tr>')
        table = ('<div class="table-wrap"><table><thead><tr><th>建頁平台</th><th>最新最佳</th><th>期間最佳</th>'
                 f'<th>進前 {data["target"]} 名 / 快照</th><th>最後上榜</th><th>建頁方式</th></tr></thead>'
                 f'<tbody>{"".join(rows)}</tbody></table></div>') if rows else (
                 '<p class="empty">這段期間沒有找到符合已確認網址格式的上榜頁面。可以改選其他關鍵字或延長時間。</p>')
        result += (f'<section class="card"><div class="host-head"><h2>搜尋結果中的平台 · {len(hits)}</h2>'
                   f'<small>有資料的關鍵字 {len(times)} / {data["terms"]}　共 {data["snapshots"]} 次快照</small></div>'
                   f'{table}<p class="host-foot">每個關鍵字每次只計最佳自然名次。最新最佳取自各詞最後一次快照，'
                   '不同關鍵字的時間可能不同。未上榜無法判定頁面被刪除。</p></section>')
    if available:
        cards = "".join(f'<article><div><h3>{e(s["name"])}</h3>{_guide(s)}</div>'
                        f'<small>{e(s["host"])}</small><p>{e(s["note"])}</p></article>' for s in available)
        title = "可自行建立公開頁面的服務" if not hits else "其他服務 · 本期未觀察到排名"
        result += (f'<section class="card"><div class="host-head"><h2>{title}</h2><small>{len(available)} 個平台</small></div>'
                   f'<div class="host-list">{cards}</div></section>')
    return result


def _directory(app, form):
    data = host_search.directory(app.store)
    rows = "".join(
        f'<tr><td><b>{e(item["name"])}</b></td><td>{e(item["domain"])}</td>'
        f'<td>{_external("https://www.wikidata.org/wiki/"+item["id"], "查閱來源")}</td></tr>' for item in data["tools"])
    table = ('<div class="table-wrap"><table><thead><tr><th>建站工具</th><th>官網網域</th><th>資料來源</th></tr></thead>'
             f'<tbody>{rows}</tbody></table></div>') if rows else '<p class="empty">目前沒有其他候選工具，按「更新公開目錄」開始查詢。</p>'
    return ('<section class="card"><div class="host-head"><h2>待核實的建站工具</h2>' + form("discover")
            + f'<button class="primary">{icon("refresh",16)}更新公開目錄</button></form></div>'
            '<p class="host-note">從 Wikidata 的建站工具分類找新服務，排除已列入的平台。這些工具可能需要自行架設，'
            '請先查閱官方發布方式與使用條款。工具官網的排名不會算成使用者作品的排名。</p>'
            f'<p class="host-meta">共 {len(data["tools"])} 項　上次更新 {_date(data["updated"])}　查詢不傳送客戶或關鍵字，也不需要 SerpAPI。</p>{table}</section>')


def _tracked(app, client, form, term):
    keywords = active_keywords(client)
    options = _options([(k,k) for k in keywords], term)
    ranks = {}
    rows = []
    for task in app.planner.tasks(client["id"]):
        if not host_health.eligible(client, task):
            continue
        kw, tid = task["keyword"], task["id"]
        if kw in keywords and kw not in ranks:
            run = app.store.conn.execute("""SELECT id,fetched_at FROM runs WHERE client_id=? AND keyword=? AND provider!='demo'
                AND fetched_at<=strftime('%Y-%m-%dT%H:%M:%S','now','localtime') ORDER BY fetched_at DESC,id DESC LIMIT 1""",
                (client["id"], kw)).fetchone()
            ranks[kw] = ({normalize_url(r["url"]): r["rank"] for r in reversed(app.store.results(run["id"])) if match_service(r["url"])},
                         run["fetched_at"]) if run else ({}, "")
        positions, checked = ranks.get(kw, ({}, ""))
        label = _rank(positions.get(normalize_url(task["url"]))) if checked else "尚無快照"
        href = e("/plan?" + urlencode({"client":client["id"]}) + f"#task-{tid}")
        rows.append(f'<tr><td><a href="{href}">#{tid} · {e(task["title"])}</a><small>{e(task["url"])}</small></td>'
                    f'<td>{e(kw or "未指定")}</td><td>{label}<small>{_date(checked)}</small></td>'
                    f'<td>{form("health")}{_hidden(task=tid)}<button>檢查頁面</button></form></td></tr>')
    table = ('<div class="table-wrap"><table><thead><tr><th>任務與公開網址</th><th>關鍵字</th><th>最新名次</th>'
             f'<th>網頁回應</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>') if rows else (
             '<p class="empty">尚無符合條件的自有公開頁面。</p>')
    return ('<section class="card"><h2>追蹤已發布的自有頁面</h2>' + form("track")
            + f'<div class="track-fields"><label>關鍵字<select name="track_keyword" required><option value="">請選擇</option>{options}</select></label>'
              '<label>頁面網址<input name="url" type="url" placeholder="https://sites.google.com/view/your-site" maxlength="2048" required></label>'
              '<button class="primary">加入追蹤</button></div><label class="host-consent"><input required type="checkbox" name="owned" value="1"> '
              '我有權管理這個公開頁面，同意建立追蹤任務並將網址標記為可控。</label></form>'
              '<p class="host-foot">支援平台排名頁所列的託管網址。請使用 HTTPS，不含查詢參數或片段。</p></section>'
              f'<section class="card"><h2>已追蹤頁面 · {len(rows)}</h2>{table}'
              '<p class="host-foot">檢查頁面時只確認該網址的 HTTP 回應，不推斷是否收錄。排名來自各關鍵字的最新真實搜尋快照。</p></section>')


def render(app, q, error=""):
    clients = app.cfg.clients
    if not clients:
        return document("找宿主", '<h1>找宿主</h1><p>請先<a href="/clients/new">建立客戶與關鍵字</a>。</p>', active="plan").encode()
    client = app.cfg.find(q.get("client", clients[0]["id"]))
    if not client:
        return None
    cid = client["id"]
    term, days, tab = params(client, q)
    if tab == "tavily":
        data = host_tavily.overview(app.cfg, app.store, q.get("topic", ""), q.get("top", host_tavily.DEFAULT_TOP))
        if data["topic"] == host_tavily.SITEWIDE:
            term = None

    def form(action):
        return f'<form method="post" action="{PATH}">' + _hidden(
            client=cid, csrf=app.publisher.csrf, keyword=term, days=days, tab=tab, action=action)

    tabs = "".join(f'<a href="{e(location(cid,term,days,k))}"{" aria-current=page" if k == tab else ""}>{label}</a>'
                   for k,label in TITLES.items())
    switch = _options([(c["id"], c["name"]) for c in clients], cid)
    filters = {k: q[k] for k in ("topic", "top") if tab == "tavily" and k in q}
    choose = (f'<form class="host-switch" action="{PATH}">{_hidden(tab=tab,days=days,**filters)}'
              f'<select aria-label="客戶" name="client">{switch}</select><button>切換</button></form>') if len(clients)>1 else ""
    msg = error or q.get("msg", "")
    notice = (f'<div class="flash{" host-error" if error else ""}" role="{"alert" if error else "status"}">{e(msg)}'
              f'<button class="tool" aria-label="關閉提示">{icon("close",16)}</button></div>') if msg else ""
    if tab == "tavily":
        content = _tavily(app, client, term, days, form, q, error, data)
    elif tab == "directory":
        content = _directory(app, form)
    elif tab == "tracked":
        content = _tracked(app, client, form, term)
    else:
        content = _platforms(app, client, term, days, form, error if q.get("action") == "save_key" else "")
    body = (f'<div class="host-view"><a class="host-back" href="/plan?{e(urlencode({"client":cid}))}">{icon("arrow-left",16)} 壓制規劃</a>'
            f'<header class="page-heading"><div><h1>找宿主</h1><p>{e(client["name"])} · 瀏覽公開標籤目錄、查閱官方說明、尋找建頁平台與追蹤自有頁面。</p></div>{choose}</header>'
            f'<nav class="host-tabs" aria-label="建頁平台">{tabs}</nav>{notice}{content}</div>')
    return document("找宿主",body,active="plan", client_id=cid, css=(STATIC/"hosts.css").read_text(encoding="utf-8"),
                    js=(STATIC/"hosts.js").read_text(encoding="utf-8")).encode()

