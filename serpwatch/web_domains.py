"""網域掃描、WordPress 連結、文章和 Google 收錄。"""
from __future__ import annotations

import secrets
from html import escape as e
from urllib.parse import urlencode, urlsplit

from .config import active_keywords
from .domain_content import KINDS
from .domain_watch import SUFFIXES, LIMIT, FEED_LIMIT, stamp
from .effects import render_effects
from .ui import STATIC, document, icon
from .web_accounts import _hidden, _options

TABS = {"scan": "過期網域", "build": "一鍵建站", "sites": "WordPress 網站", "articles": "長短文與收錄"}
STATUS = {"waiting": ("待查詢", ""), "registered": ("已註冊", "working"), "expired": ("已過到期日", "waiting"),
          "redemption": ("贖回期", "suppress"), "pending_delete": ("待刪除", "waiting"),
          "not_found": ("查無登記", ""), "error": ("查詢失敗", "rejected"),
          "rate_limited": ("已限流", "rejected"), "unsupported": ("不支援查詢", "")}
STATES = {"draft": ("本機草稿", ""), "pending": ("發布待確認", "waiting"),
          "unknown": ("待核對", "waiting"), "published": ("已公開", "closed")}
INDEX = {"indexed": ("已收錄", "closed"), "excluded": ("未收錄", "waiting"), "error": ("查詢失敗", "rejected"),
         "unknown": ("無法確認", ""), "": ("待檢查", "")}
CONSOLE = '<a href="https://search.google.com/search-console" target="_blank" rel="noreferrer">Search Console ↗</a>'
SOURCE = '<a href="https://inventory.auctions.godaddy.com/" target="_blank" rel="noreferrer">GoDaddy 到期拍賣清單 ↗</a>'


def link(cid, tab="scan", **args):
    return "/domains?" + e(urlencode(dict(client=cid, tab=tab, **args)))


def badge(pair):
    label, style = pair
    return f'<span class="st {style}">{label}</span>'


def form(app, cid, tab, **fields):
    return ('<form method="post" action="/domains">' +
            _hidden(client=cid, csrf=app.publisher.csrf, tab=tab, **fields))


def _results(app, cid):
    watch = app.content.watch
    job = watch.job(cid)
    items = watch.rows(cid)
    connected = {}
    for site in app.content.sites(cid):
        if site["connected"]:
            host = urlsplit(site["site"]).hostname.removeprefix("www.")
            connected.setdefault(host, []).append(site["id"])
    rows = []
    for row in items:
        domain = row["domain"]
        action, label = ("remove", "移除") if row["pinned"] else ("pin", "固定追蹤")
        origin = "指定網域" if row["pinned"] else "拍賣候選"
        if row["pinned"] and row["auction_at"]:
            origin += " · 拍賣候選"
        if row["auction_at"]:
            origin += " " + stamp(row["auction_at"])[:5]
        write = f' · <a href="{link(cid,"build",domain=domain)}">設定建站</a>'
        if domain in connected:
            ids = connected[domain]
            target = link(cid, "articles", new=1, site_id=ids[0]) if len(ids)==1 else link(cid, "sites")
            write = f' · <a href="{target}">WordPress 撰文</a>'
        rows.append(
            f'<tr data-status="{row["status"]}"><td><strong>{e(domain)}</strong><p class="tiny">{origin}{write}</p></td>'
            f'<td>{badge(STATUS[row["status"]])}</td><td class="num">{row["expires_at"][:10] or "—"}</td>'
            f'<td class="desc">{e(row["detail"] or "等待註冊局回應")}</td><td class="num">{stamp(row["checked"])}</td>'
            f'<td>{form(app, cid, "scan", action=action, domain=domain)}'
            f'<button class="quiet"{" disabled" if job["busy"] else ""}>{label}</button></form></td></tr>')
    status = e(job["message"]) or "尚未執行掃描"
    filters = {"": "全部狀態", **{k: v[0] for k, v in STATUS.items()}}
    daily = (f'<span class="tiny">下次掃描 {stamp(job["next_run"]) if job["next_run"] else "本次結束後排定"}</span>'
             f'{form(app, cid, "scan", action="stop")}<button class="quiet">停用每日掃描</button></form>') if job["daily"] else ""
    table = (
        '<div class="table-wrap"><table><thead><tr><th>網域 / 來源</th><th>登記狀態</th><th>到期日（UTC）</th>'
        f'<th>註冊局說明</th><th>最近查詢</th><th>操作</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        '<p class="empty" data-none hidden>沒有符合條件的網域。</p>'
    ) if rows else (
        f'<div class="blank">{icon("globe", 27)}<h3>目前沒有追蹤中的網域</h3>'
        '<p>搜尋到期拍賣，或貼上手邊的網域清單。查詢結果會顯示在這裡。</p></div>')
    return (
        f'<section id="domain-results" class="card" data-busy="{int(job["busy"])}" '
        f'data-url="/domains/results?{e(urlencode({"client":cid}))}">'
        f'<div class="dhead"><h2>掃描結果 <small>{len(rows)} 筆</small></h2><div class="dline">{daily}'
        f'<select data-filter aria-label="篩選網域狀態">{_options(filters)}</select></div></div>'
        f'<p class="scan-status" role="status">{icon("refresh" if job["busy"] else "clock", 16)}{status}</p>{table}'
        '<p class="footnote">拍賣中、已到期或查無登記均不代表可註冊。取得管理權後可使用「一鍵建站」，GoDaddy 新網域可自動加入 Cloudflare。</p></section>'
    )


def _scan(app, cid, values):
    job = app.content.watch.job(cid)
    submitted = values.get("action") == "scan"
    feed = values.get("feed") == "1" if submitted else job["feed"] or not job["message"]
    daily = values.get("daily") == "1" if submitted else job["daily"]
    return (
        '<div class="dgrid"><section class="card scanbox"><h2>' + icon("search", 19) + '搜尋到期拍賣</h2>'
        f'{form(app, cid, "scan", action="scan")}<div class="dcols"><label>網域後綴'
        f'<select name="suffix">{_options(SUFFIXES, values.get("suffix",job["suffix"]))}</select></label>'
        '<label>名稱包含 <small>選填</small>'
        f'<input name="terms" maxlength="640" value="{e(values.get("terms",job["terms"]))}" placeholder="例如 taiwan, tech"></label></div>'
        '<div class="checks"><label><input type="checkbox" name="feed" value="1"'
        f'{" checked" if feed else ""}> 搜尋 {SOURCE}</label>'
        f'<label><input type="checkbox" name="daily" value="1"{" checked" if daily else ""}> 每日自動掃描</label></div>'
        f'<p class="tiny">英數片段符合任一個即可，每次最多 {FEED_LIMIT} 筆並複查固定清單。關閉拍賣搜尋可只查指定網域。每日排程需開啟工作台服務。</p>'
        f'<div class="dactions"><button class="primary" data-scan>{icon("search",16)}儲存並掃描</button></div></form></section>'
        '<section class="card scanbox"><h2>' + icon("list", 19) + '追蹤指定網域</h2>'
        f'{form(app,cid,"scan", action="import")}<textarea name="domains" aria-label="指定網域清單" rows="4" required maxlength="30000" '
        f'placeholder="example.com&#10;example.tw&#10;example.com.tw">{e(values.get("domains",""))}</textarea>'
        f'<div class="checks"><label><input type="checkbox" name="variants" value="1"'
        f'{" checked" if values.get("variants") == "1" else ""}> 只填名稱，同時追蹤 .com、.tw、.com.tw</label></div>'
        f'<p class="tiny">一行一個或用逗號分隔，最多追蹤 {LIMIT} 個。拍賣清單未必涵蓋台灣網域，指定網域會直接查詢註冊局。</p>'
        f'<div class="dactions"><button data-scan>{icon("plus",16)}加入並掃描</button></div></form></section></div>'
        + _results(app, cid)
    )


def _site_card(app, cid, site):
    sid = site["id"]
    url = e(site["site"])
    if not site["connected"]:
        return (f'<section class="card"><div class="dhead"><h2>{url}</h2>{badge(("已解除", ""))}</div>'
                '<p class="muted">使用相同站址重新連結即可繼續管理原有文章。</p></section>')
    start = form(app,cid,"sites",site_id=sid,version=site["version"])
    if not site["prop"]:
        google = (
            '<details><summary>連結 Google Search Console</summary>'
            f'<p class="tiny">選填。在 Google Cloud 啟用 Search Console API，將服務帳戶信箱設為 {CONSOLE} 資源的完整使用者。'
            '載入服務帳戶 JSON 後，工作台運行期間會每天檢查已公開的文章。</p>'
            f'{start}<label>資源名稱<input name="prop" placeholder="{url}/ 或 sc-domain:example.com"></label>'
            '<label>服務帳戶 JSON<input type="file" data-grant required accept=".json,application/json"></label>'
            '<input type="hidden" name="grant"><button name="action" value="link_gsc">驗證並連結</button></form></details>')
    else:
        submission = (f'<p class="tiny">最近提交 {e(site["submitted"][:16].replace("T"," "))}，處理進度請至 {CONSOLE} 確認。</p>'
                      if site["submitted"] else "")
        google = (
            f'<div class="dhead"><strong>Search Console · {e(site["prop"])}</strong>{start}'
            '<button class="quiet" name="action" value="unlink_gsc" data-confirm="解除 Search Console 連結並停止每日檢查？">解除連結</button></form></div>'
            f'{start}<label>Sitemap 網址<input type="url" required name="sitemap" value="{e(site["sitemap"] or site["site"]+"/wp-sitemap.xml")}"></label>'
            '<p class="tiny">先確認網站實際的 Sitemap 路徑。通常只需提交一次，Google 會自行重新讀取。</p>'
            f'<button name="action" value="sitemap">提交 Sitemap</button></form>{submission}')
    return (
        f'<section class="card wpsite"><div class="dhead"><h2>{url}</h2>{badge(("已連結", "closed"))}</div>'
        f'<p class="muted">{icon("account", 16)} {e(site["identity"])} · 已驗證發文權限</p>'
        f'<div class="dline"><a class="btn" href="{link(cid,"articles",new=1,site_id=sid)}">{icon("edit",16)}撰寫文章</a>'
        f'<a href="{url}/wp-admin/" target="_blank" rel="noreferrer">網站後台 ↗</a>{start}'
        '<button class="quiet" name="action" value="disconnect" data-confirm="移除此網站的 WordPress 及 Google 本機授權？文章與紀錄將保留。">解除網站連結</button></form></div>'
        f'<div class="google">{google}</div></section>')


def _sites(app, cid, values):
    address = values.get("site","")
    if any(ch in address for ch in ("@", "?", "#")):
        address = ""
    cards = "".join(_site_card(app,cid,s) for s in app.content.sites(cid))
    if not cards:
        cards = ('<section class="card connect-note"><h2>如何取得應用程式密碼？</h2><ol>'
                 '<li>登入自己的 WordPress 後台，開啟「使用者 → 個人資料」。</li>'
                 '<li>找到「應用程式密碼」，輸入 SerpWatch 並新增密碼。使用者必須有發布文章的權限。</li>'
                 '<li>將產生的密碼填入連結表單。成功後就能在工作台撰寫、發布及更新文章。</li></ol>'
                 '<a target="_blank" rel="noreferrer" href="https://developer.wordpress.org/rest-api/using-the-rest-api/authentication/">WordPress 官方說明 ↗</a></section>')
    return (
        '<div class="dgrid sites"><section class="card"><h2>連結現有 WordPress</h2>'
        f'{form(app,cid,"sites",action="connect")}<label>網站首頁網址<input required type="url" name="site" '
        f'placeholder="https://example.com" value="{e(address)}"></label>'
        f'<label>WordPress 使用者名稱<input required name="username" autocomplete="off" value="{e(values.get("username",""))}"></label>'
        '<label>應用程式密碼<input required type="password" autocomplete="new-password" name="password" placeholder="由 WordPress 個人資料產生"></label>'
        '<p class="tiny">僅連結你管理的 HTTPS 網站。請勿使用登入密碼。授權資料存放於這台電腦的私人目錄。</p>'
        f'<button class="primary">{icon("link",16)}驗證並連結網站</button></form></section><div>{cards}</div></div>')


def _articles(app, cid):
    rows = []
    for a in app.content.articles(cid):
        state = ("更新草稿", "") if a["url"] and a["state"] == "draft" else STATES[a["state"]]
        index = badge(INDEX[a["inspection"]]) if a["url"] else "—"
        rows.append(
            f'<tr><td><a href="{link(cid,"articles",article=a["id"])}"><strong>{e(a["title"])}</strong></a>'
            f'<p class="tiny">{e(a["site"] or "尚未指定網站")}</p></td><td>{KINDS[a["kind"]]}</td>'
            f'<td>{e(a["keyword"] or "—")}</td><td>{badge(state)}</td><td>{index}</td>'
            f'<td>{e(a["updated_at"][:16].replace("T"," "))}</td></tr>')
    if rows:
        return ('<section class="card"><div class="dhead"><h2>文章清單</h2><p class="tiny">點選標題查看收錄及關鍵字排名</p></div>'
                '<div class="table-wrap"><table><thead><tr><th>標題 / 網站</th><th>類型</th><th>關鍵字</th><th>發布狀態</th>'
                f'<th>Google 收錄</th><th>最後編輯</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div></section>')
    return ('<section class="card blank">' + icon("file",30) + '<h3>撰寫第一篇文章</h3>'
            '<p>從客戶清單選取關鍵字，用長文解答完整問題，或用短文分享具體資訊。未連結網站也可先存草稿。</p>'
            f'<div class="dline"><a class="btn" href="{link(cid,"articles",new=1,kind="long")}">寫長文</a>'
            f'<a class="btn" href="{link(cid,"articles",new=1,kind="short")}">寫短文</a></div></section>')


def _published(app, cid, a, site):
    if not a.get("url") or not site:
        return ""
    url = e(a["url"])
    if site["prop"] and site["connected"] and a["state"] == "published":
        check = form(app,cid,"articles",action="inspect",article=a["id"]) + '<button>檢查 Google 收錄</button></form>'
    elif a["state"] == "published":
        check = f'<a href="{link(cid,"sites")}">連結 Search Console 開啟每日檢查</a>'
    else:
        check = "顯示上次發布的紀錄。"
    return (f'<section class="card"><div class="dhead"><h2>Google 收錄</h2>{badge(INDEX[a["inspection"]])}</div>'
            f'<a class="article-url" href="{url}" target="_blank" rel="noreferrer">{url} ↗</a>'
            f'<input type="hidden" id="post-url" value="{url}"><p class="tiny">{e(a["coverage"])} 最近檢查 {stamp(a["inspected"])}</p>'
            f'<div class="dline">{check}<button type="button" data-copy="post-url">複製網址</button>{CONSOLE}</div>'
            '<p class="tiny">可將完整網址貼入「網址檢查」確認索引或要求建立索引。已收錄不代表特定關鍵字一定上榜。</p></section>')


def _recover(app, cid, a):
    if a["id"] in app.content.publishing:
        return '<div class="card">發布中，請稍後重新整理。</div>'
    start = form(app,cid,"articles",article=a["id"],version=a["version"])
    return (f'<section class="card"><h2>核對發布結果</h2><p class="down">{e(a["error"])}</p>'
            '<p class="muted">系統已停止重送。請先到 WordPress 確認這次內容是否已公開。</p>'
            f'{start}<label>如已公開，填入這篇文章的 WordPress 編號<input type="number" name="post_id" min="1" required '
            f'value="{a["post_id"] or ""}"></label><button name="action" value="recover">核對並連結文章</button></form>'
            f'{start}<label><input required type="checkbox" name="confirmed" value="1"> 我已確認這次內容沒有發布</label>'
            '<button name="action" value="reset">退回草稿</button></form></section>')


def _editor(app, client, q, a, values):
    cid = client["id"]
    sites = app.content.sites(cid)
    keywords = active_keywords(client)
    data = {**a, **values} if values.get("action") in ("save","publish") else a
    locked = a.get("state") in ("pending", "unknown")
    site_id = str((a if a.get("post_id") else data).get("site_id") or (q.get("site_id", "") if not a else ""))
    selected = next((s for s in sites if str(s["id"]) == site_id), None)
    options = "".join(
        f'<option data-version="{s["version"]}" value="{s["id"]}"{" selected" if s==selected else ""}>'
        f'{e(s["site"])} · {e(s["identity"]) if s["connected"] else "已解除連結"}</option>'
        for s in sites if (s["connected"] or s == selected) and (not a.get("post_id") or s==selected))
    if not a.get("post_id"):
        options = '<option value="">先存本機草稿</option>' + options
    kw = data.get("keyword","")
    kind = data.get("kind", q.get("kind", "long"))
    words = _options({"": "選擇追蹤關鍵字", **{k:k for k in keywords}}, kw)
    title = e(data.get("title",""))
    body = e(data.get("body",""))
    action = "更新已發布文章" if a.get("post_id") else "發布到 WordPress"
    buttons = (
        '<div class="dactions"><button name="action" value="save">儲存草稿</button>'
        f'<button name="action" value="publish" class="primary" data-publish>{icon("send",16)}{action}</button></div>'
    ) if not locked else ""
    start = form(app,cid,"articles",nonce=data.get("nonce") or secrets.token_hex(16),article=a.get("id",""),
                 version=data.get("version",""),site_version=selected["version"] if selected else "")
    editor = (
        '<section class="card editor"><div class="dhead"><h2>文章內容</h2>'
        f'{badge(STATES[a["state"]]) if a else ""}</div>{start}<fieldset{" disabled" if locked else ""}>'
        '<div class="dcols"><label>文章類型<select name="kind">' + _options(KINDS, kind) + '</select></label>'
        f'<label>追蹤關鍵字<select name="keyword">{words}</select></label></div>'
        f'<label>發布網站<select name="site_id">{options}</select></label>'
        f'<label>文章標題<input required name="title" value="{title}" maxlength="200"></label>'
        '<label>內文<textarea required name="body" rows="15" maxlength="120000" '
        f'placeholder="用空行分段，發布時會保留換行。">{body}</textarea></label></fieldset>'
        f'<p class="tiny" data-count></p>{buttons}</form></section>')
    side = (
        '<section class="card guide"><h2>撰寫與追蹤</h2><p data-tip></p>'
        '<p>追蹤關鍵字只用於比對 Google 排名，系統不會將它自動插入文章。請寫出對讀者有用的原創內容。</p>'
        f'<div class="dline"><a href="{link(cid,"sites")}">管理網站</a>'
        f'<a href="/clients?{e(urlencode({"client":cid}))}">管理關鍵字</a></div></section>')
    effects = ""
    if a.get("state") == "published":
        effects = render_effects(app.planner, {"client_id":cid, "keyword":a["keyword"]},
                                 dict(state="published", result_url=a["url"], updated_at=a["published_at"]))
    return (f'<div class="dgrid writing">{editor}<aside>{_recover(app,cid,a) if locked else ""}'
            f'{_published(app,cid,a,selected)}{side}</aside></div>{effects}')


def render(app, q, *, results=False, error="", form=None):
    values = form or {}
    clients = app.cfg.clients
    client = app.cfg.find(q.get("client")) if "client" in q else next(iter(clients), None)
    if not client:
        if results or clients:
            return None
        return document("網域與收錄", '<h1>網域與收錄</h1><p>請先到<a href="/clients">客戶與關鍵字</a>新增客戶。</p>',
                        active="domains").encode()
    cid = client["id"]
    if results:
        return _results(app,cid).encode()
    tab = q.get("tab") if q.get("tab") in TABS else "scan"
    editing = tab == "articles" and (q.get("new") or q.get("article") or values.get("action") in ("save", "publish"))
    if tab == "build":
        from . import web_provision
        body = web_provision.view(app, cid, q, values)
    elif tab == "sites":
        body = _sites(app,cid,values)
    elif editing:
        try:
            a = app.content.article(cid,q["article"]) if q.get("article") else {}
        except ValueError:
            return None
        body = _editor(app,client,q,a,values)
    elif tab == "articles":
        body = _articles(app,cid)
    else:
        body = _scan(app,cid,values)
    tabs = "".join(f'<a href="{link(cid,k)}"{" class=on aria-current=page" if tab == k else ""}>{v}</a>'
                   for k,v in TABS.items())
    switch = "".join(f'<a href="{link(c["id"],tab)}"{" class=on" if cid == c["id"] else ""}>{e(c["name"])}</a>'
                     for c in clients)
    title = "網域與收錄"
    primary = (f'<a class="btn" href="{link(cid,"articles")}">{icon("arrow-left",16)}文章清單</a>' if editing else
               f'<a class="btn {"primary" if tab=="articles" else ""}" href="{link(cid,"articles",new=1)}">{icon("edit",16)}撰寫文章</a>')
    head = (f'<header class="page-heading"><div><h1>{title}</h1><p>追蹤網域到期狀態，在自有網站發布文章並查看 Google 收錄與排名。</p></div>'
            f'<div class="dline"><details class="pop pick"><summary>{icon("clients",16)}{e(client["name"])}{icon("down",14)}</summary>'
            f'<nav class="popup" aria-label="切換客戶">{switch}</nav></details>{primary}</div></header>'
            f'<nav class="filters" aria-label="網域與收錄選單">{tabs}</nav>')
    message = error or q.get("msg", "")
    notice = (f'<div role="{"alert" if error else "status"}" class="flash{" derror" if error else ""}">'
              f'{icon("alert" if error else "check",18)}{e(message)}'
              f'<button class="tool" aria-label="關閉提示">{icon("close",16)}</button></div>') if message else ""
    return document(title, head+notice+body, active="domains", client_id=cid,
                    css=(STATIC/"domains.css").read_text(encoding="utf-8") + (STATIC/"effects.css").read_text(encoding="utf-8"),
                    js=(STATIC/"domains.js").read_text(encoding="utf-8")).encode()
