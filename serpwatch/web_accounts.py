"""按客戶管理發布帳號與登入狀態。"""
from __future__ import annotations

from html import escape
from urllib.parse import urlencode

from . import direct
from .accounts import PLATFORMS, label as account_label
from .config import active_keywords
from .media_platforms import BROWSER_PLATFORMS, REQUIRES_PERMISSION
from .publication_tags import supports_tag, valid_tag
from .ui import STATIC, document, icon

STATES = {
    "unbound": "未登入", "waiting": "等待登入", "connected": "已連結",
    "failed": "登入失敗", "disabled": "已停用",
}
MODES = {"browser": "本機 Chrome", "api": "官方授權", "webhook": "Webhook"}


def _link(cid, path="/accounts", **params):
    return escape(path + "?" + urlencode({"client": cid, **params}))


def _hidden(**fields):
    return "".join(f'<input type="hidden" name="{key}" value="{escape(str(value))}">'
                   for key, value in fields.items())


def _options(choices, current=None):
    return "".join(f'<option value="{escape(key)}"{" selected" if current == key else ""}>{escape(label)}</option>'
                   for key, label in choices.items())


def _notice(text, error=False, action=""):
    if not text:
        return ""
    return (
        f'<div class="flash{" account-error" if error else ""}" role="{"alert" if error else "status"}">'
        f'{icon("alert" if error else "check", 17)}<p>{escape(text)}{action}</p>'
        f'<button class="tool" aria-label="關閉提示">{icon("close", 16)}</button></div>'
    )


def _manual(account):
    return (account["state"] == "connected" and account["mode"] == "browser" and account["platform"] != "vocus"
            and account.get("manual") and not account.get("identity"))


def _support(platform, update=False):
    if update:
        return "webhook", "更新既有頁面需使用已授權的外部發布流程。"
    method = direct.method(platform)
    if method == "browser":
        info = BROWSER_PLATFORMS[platform]
        hint = info["login_hint"] + info["hint"]
        if platform in ("facebook", "instagram", "threads"):
            hint += " Meta 限制未經許可的自動存取，即使已登入也適用。"
        return "browser", hint
    if method == "api":
        return "api", "此平台限制網頁腳本操作，工作台只支援官方授權直發。" + direct.HINTS[platform]
    if platform == "medium":
        return "webhook", "Medium 限制自動發文。此處未提供 Medium 自動發布，請確認服務獲得平台許可。"
    return "webhook", "這個平台尚未內建直發，需先接上可代為發布的授權服務。"


def _platform_choices(current, update):
    groups = {
        "browser": ("本機 Chrome 自動發布", []),
        "permission": ("本機 Chrome · 須事先取得書面許可", []),
        "api": ("須設定官方應用程式", []),
        "webhook": ("無內建直發 · 僅支援自有發布服務", []),
    }
    for key, name in PLATFORMS.items():
        mode, hint = _support(key, update)
        if not update:
            name = {"youtube": "YouTube 社群貼文", "github": "GitHub Gist"}.get(key, name)
        group = "permission" if mode == "browser" and key in REQUIRES_PERMISSION else mode
        groups[group][1].append(
            f'<option value="{escape(key)}"{" selected" if key == current else ""} '
            f'data-method="{mode}" data-hint="{escape(hint)}" '
            f'data-api="{escape(direct.HINTS.get(key, "") if not update else "")}" '
            f'data-permission="{int(key in REQUIRES_PERMISSION and not update)}">{escape(name)}</option>'
        )
    return "".join(f'<optgroup label="{title}">{"".join(options)}</optgroup>'
                   for title, options in groups.values() if options)


def _guide(cid, platform, mode, task, update):
    _, hint = _support(platform, update)
    if mode == "api" and direct.method(platform) == "browser":
        hint = direct.HINTS[platform]
    if mode == "webhook" and not update and direct.method(platform) != "webhook":
        hint = "使用已授權的外部發布服務。"
    return (
        '<aside class="card account-guide" aria-live="polite">'
        f'<h2 data-guide-title>{MODES[mode]}</h2><p data-hint>{escape(hint)}</p>'
        f'<div class="account-next" data-mode="browser"{"" if mode == "browser" else " hidden"}>'
        '<span class="chip owned">本機瀏覽器自動發布</span>'
        '<p>每個帳號使用獨立的 Chrome 視窗。辨識身分後會自動關閉，登入狀態保留在這台電腦。</p>'
        '<p>之後在工作台選帳號，填寫內容並按「立即發布」。若身分、權限或畫面不符，會停止並提示原因。</p></div>'
        f'<div class="account-next" data-mode="api"{"" if mode == "api" else " hidden"}>'
        '<span class="chip">使用自有應用程式</span>'
        '<p>這個方式需要管理員先設定平台應用程式。之後每個帳號只要登入並允許發文，就能在工作台發布。</p>'
        f'<p><a data-app-link href="{_link(cid, apps=platform, **task)}">設定平台應用程式</a></p></div>'
        f'<div data-mode="webhook"{"" if mode == "webhook" else " hidden"}>'
        f'<p><a href="{_link(cid, "/plan/publish/settings", **task)}">設定發布 Webhook</a></p>'
        '<p>請先確認服務可自動發文並回傳公開網址。僅登入網站無法取得此權限。</p></div>'
        '</aside>'
    )



def _apps(app, cid, accounts, platform, resume, notice, task):
    if platform not in direct.OAUTH:
        platform = "facebook"
    config = app.direct.config(platform)
    account = next((a for a in accounts if str(a["id"]) == str(resume) and a["mode"] == "api"
                    and a["platform"] == platform), None)
    extra = _hidden(account_id=account["id"], version=account["version"]) if account else ""
    fields = _hidden(client=cid, csrf=app.publisher.csrf, action="configure_app", platform=platform,
                     app_rev=config.get("rev", ""), **task)
    redirect = config.get("redirect_uri") or f"http://127.0.0.1:{app.direct.port}{direct.CALLBACK}"
    tabs = "".join(f'<a href="{_link(cid, apps=key, **task)}"{" aria-current=page" if platform == key else ""}>'
                   f'{escape(PLATFORMS[key])}</a>' for key in direct.OAUTH)
    scope = direct.scopes(platform, account["external_id"] if account else "")
    if platform == "linkedin" and not account:
        scope += "（公司頁使用 " + direct.scopes(platform, "1") + "）"
    button = "儲存並登入 " + account["alias"] if account else "儲存設定"
    warning = "更新設定後，此平台的所有帳號都需要重新授權。" if config else "儲存後可供所有客戶的帳號共用。"
    required = "" if config or platform == "x" else "required"
    return (
        f'<a class="account-back" href="{_link(cid, **task)}">{icon("arrow-left", 16)}媒體帳號</a>'
        '<header class="page-heading"><div><h1>平台應用程式</h1><p>管理員設定一次，每個媒體帳號各自授權。</p></div></header>'
        f'{notice}<nav class="account-providers" aria-label="選擇應用程式">{tabs}</nav>'
        f'<div class="account-grid"><form class="card account-editor" method="post" action="/accounts" autocomplete="off">'
        f'{fields}{extra}<div class="account-fixed"><h2>{escape(PLATFORMS[platform])}</h2>'
        f'<span class="chip">{"已設定" if config else "未設定"}</span></div>'
        '<label for="app-id">應用程式 ID（Client ID）</label>'
        f'<input id="app-id" name="app_id" value="{escape(config.get("client_id",""))}" required maxlength="512">'
        '<label for="app-secret">應用程式密鑰（Client Secret）</label>'
        f'<input id="app-secret" name="app_secret" type="password" autocomplete="new-password" maxlength="2048" {required} '
        f'placeholder="{"留空保留原密鑰" if config else "X 公開用戶端可留空" if platform == "x" else "由平台開發者後台取得"}">'
        '<label for="redirect">授權回呼網址（Redirect URI）</label>'
        f'<input id="redirect" type="url" name="redirect_uri" value="{escape(redirect)}" required>'
        '<small>請將相同網址登記到平台。若平台要求 HTTPS，請只轉發這個回呼路徑至本機。</small>'
        f'<footer><a class="btn" href="{_link(cid, **task)}">返回帳號</a><button class="primary">{escape(button)}</button></footer>'
        f'</form><aside class="card account-guide"><h2>取得發布權限</h2><p>{escape(direct.HINTS[platform])}</p>'
        f'<p><a href="{direct.CONSOLES[platform]}" target="_blank" rel="noreferrer">開啟平台開發者後台 ↗</a></p>'
        f'<p>建立 OAuth 應用程式並申請以下權限</p><code>{escape(scope)}</code>'
        f'<p class="account-next">{warning}</p></aside></div>'
    )



def _editor(client, csrf, account, values, notice, task, update):
    cid = client["id"]
    back = _link(cid, **task)
    title = "編輯媒體帳號" if account else "新增媒體帳號"
    fields = _hidden(client=cid, csrf=csrf, action="edit" if account else "create", **task)
    if account:
        platform, mode = account["platform"], account["mode"]
        fields += _hidden(account_id=account["id"], version=values.get("version", account["version"]),
                          platform=platform, mode=mode)
        identity = "已手動確認" if _manual(account) else escape(account.get("identity") or "尚未驗證")
        selectors = (
            f'<div class="account-fixed"><b>{escape(PLATFORMS.get(platform, platform))}</b>'
            f'<span class="chip">{MODES[mode]}</span></div>'
            f'<p class="muted">登入身分　{identity}</p>'
        )
        advanced = ""
        buttons = f'<button class="primary">{icon("check", 16)}儲存變更</button>'
    else:
        platform = values.get("platform", "vocus")
        if platform not in PLATFORMS:
            platform = "vocus"
        mode = _support(platform, update)[0]
        if values.get("mode") == "webhook":
            mode = "webhook"
        elif not update and values.get("mode") == "api" and platform in direct.OAUTH:
            mode = "api"
        selectors = (
            '<label for="platform">媒體平台</label>'
            f'<select id="platform" name="platform">{_platform_choices(platform, update)}</select>'
        )
        advanced = (
            f'<details class="account-advanced"{" open" if mode == "webhook" else ""}>'
            f'<summary>進階設定<span>{MODES[mode]}</span>{icon("down", 15)}</summary>'
            '<label for="mode">登入方式</label>'
            f'<select id="mode" name="mode">{_options(MODES, mode)}</select>'
        )
        buttons = ('<button>僅新增</button>'
                   f'<button class="primary" name="login_now" value="1">{icon("link", 16)}新增並登入</button>')
    data = {**(account or {}), **values}

    def value(key):
        return escape(data.get(key) or "")

    permit = mode == "browser" and platform in REQUIRES_PERMISSION
    checked = (values.get("browser_permit") == "1" if values.get("action") else account and account.get("permitted"))
    permission = (
        f'<fieldset data-mode="browser" data-permit{"" if permit else " hidden disabled"}>'
        '<label class="account-consent"><input type="checkbox" name="browser_permit" value="1" '
        f'{"checked" if checked else ""}{"" if account else " required"}>'
        '<span>我已取得 YouTube 的事先書面許可，可用本機瀏覽器自動操作。</span></label>'
        '<small>若要上傳影片，請在進階設定選擇官方授權。</small>'
        '</fieldset>'
    ) if not account or permit else ""
    salon = mode == "browser" and platform == "vocus"
    back_link = "" if task else f'<a class="account-back" href="{back}">{icon("arrow-left", 16)}媒體帳號</a>'
    return (
        f'{back_link}<header class="page-heading"><div><h1>{title}</h1><p>{escape(client["name"])}</p></div></header>'
        f'{notice}<div class="account-grid"><form class="card account-editor" action="/accounts" method="post">'
        f'{fields}{selectors}<label for="alias">帳號別名</label>'
        f'<input id="alias" name="alias" value="{value("alias")}" maxlength="160" placeholder="例如 品牌編輯部" required>'
        '<small>選擇發布帳號時會顯示這個名稱，建議用容易辨識的別名。</small>'
        f'<fieldset data-mode="browser" data-salon{"" if salon else " hidden disabled"}>'
        '<label for="salon">目標沙龍名稱</label>'
        f'<input id="salon" name="salon" value="{value("salon")}" maxlength="160" required placeholder="填入方格子上的完整沙龍名稱">'
        '<small>請與方格子顯示的名稱完全一致，並確認登入帳號有發布權限。</small>'
        '<label for="category">分類<span>選填</span></label>'
        f'<input id="category" name="category" value="{value("category")}" maxlength="160" placeholder="填入沙龍內的分類名稱"></fieldset>'
        f'<fieldset data-mode="api"{"" if mode == "api" and platform in ("facebook","linkedin") else " hidden disabled"}>'
        f'<label for="page-id"><b data-page-label>{"組織 ID" if platform=="linkedin" else "粉絲專頁 ID"}</b><span>選填</span></label>'
        f'<input id="page-id" name="external_id" inputmode="numeric" pattern="[1-9][0-9]*" maxlength="25" value="{value("external_id")}">'
        '<small data-target-hint>管理多個專頁時，請填寫要發布的專頁 ID。</small></fieldset>'
        f'{permission}{advanced}<fieldset data-mode="webhook"{"" if mode == "webhook" else " hidden disabled"}>'
        '<label for="external-id">外部帳號識別碼</label>'
        f'<input id="external-id" name="external_id" value="{value("external_id")}" maxlength="160" required placeholder="輸入發布系統中的帳號代號">'
        '<small>使用發布系統可辨識的代號。請勿輸入密碼或權杖。</small></fieldset>'
        f'{"</details>" if advanced else ""}'
        f'<footer><a class="btn" href="{back}">取消</a>{buttons}</footer></form>'
        f'{_guide(cid, platform, mode, task, update)}</div>'
    )


def _compose(client, csrf, account, notice, values):
    cid = client["id"]
    back = _link(cid)
    keywords = {kw: kw for kw in active_keywords(client)}
    options = _options(keywords, values.get("keyword"))
    preview = ""
    if supports_tag(account):
        options = "".join(
            f'<option value="{escape(word)}" data-taggable="{int(valid_tag(word))}"'
            f'{" selected" if word == values.get("keyword") else ""}>{escape(word)}</option>'
            for word in keywords)
        preview = (f'<small class="tag-preview" data-tag-preview="{escape(account["platform"])}" aria-live="polite">'
                   '選擇一個與作品相關的關鍵字，下一步會預選為公開標籤，可取消。選「全部」只用於追蹤。</small>')
    fields = _hidden(client=cid, csrf=csrf, account_id=account["id"], version=account["version"], action="compose")
    mode, hint = _support(account["platform"])
    if account["mode"] == "api":
        mode, hint = "api", direct.HINTS[account["platform"]]
    if account["mode"] == "webhook":
        mode, hint = "webhook", "透過此客戶的授權流程發布。"
    guide = f'<aside class="card account-guide"><h2>{MODES[mode]}</h2><p>{escape(hint)}</p></aside>'
    return (
        f'<a class="account-back" href="{back}">{icon("arrow-left", 16)}媒體帳號</a>'
        f'<header class="page-heading"><div><h1>撰寫文章</h1><p>{escape(client["name"])}</p></div></header>{notice}'
        f'<div class="account-grid"><form class="card account-editor" method="post" action="/accounts">{fields}'
        f'<strong>{escape(PLATFORMS[account["platform"]])}</strong><p>{escape(account_label(account))}</p>'
        '<label for="headline">公開標題</label>'
        f'<input name="headline" id="headline" value="{escape(values.get("headline",""))}" maxlength="250" required autofocus>'
        '<label for="keyword">追蹤關鍵字</label><select name="keyword" id="keyword">'
        f'<option value="">全部啟用中的關鍵字</option>{options}</select>{preview}'
        '<small>下一步會建立壓制任務與草稿，進入編輯器後可填寫正文、核對帳號。</small>'
        f'<footer><a href="{back}" class="btn">取消</a><button class="primary">繼續撰寫 {icon("chevron", 15)}</button>'
        f'</footer></form>{guide}</div>'
    )


def _row(cid, csrf, account, task):
    aid, state = account["id"], account["state"]
    platform, mode = account["platform"], account["mode"]
    alias = escape(account["alias"])
    destination = account["salon"] if mode == "browser" else account["external_id"]
    details = " · ".join(escape(s) for s in (destination, account.get("category") if mode == "browser" else "") if s)
    identity = escape(account.get("identity") or "")
    connection = MODES.get(mode, "舊版連線已停用")
    if mode == "browser":
        connection += " · " + ("自動發布" if platform in direct.BROWSER_AUTO and not account["manual"] and account.get("permitted", True) else "需授權")
    status = STATES[state]
    style = {"connected": "closed", "failed": "rejected", "waiting": "waiting"}.get(state, "")
    message = escape(account.get("message") or "")
    if state == "connected":
        if _manual(account):
            status, style, message = "未驗證", "working", "請重新登入驗證"
        elif identity:
            status = "已驗證"
            if account.get("verified_at"):
                message = escape(str(account["verified_at"]).replace("T", " ")[:16])
    latest = ""
    if state == "connected" and not account.get("manual") and not task and not account.get("pending_task"):
        latest = f'<a href="{_link(cid, write=aid)}">{icon("edit", 13)} 撰寫文章</a>'
    if account["last_task"]:
        receipt = _link(cid, "/plan/publish", task=account["last_task"])
        latest += f'<a href="{receipt}#effects">最近文章與效果 {icon("chevron", 13)}</a>'
    login = ""
    if state not in ("disabled", "waiting"):
        label = "重新登入" if state in ("connected", "failed") else "登入"
        action = "login"
        if mode == "browser" and platform in direct.OAUTH and platform not in direct.BROWSER_AUTO:
            label, action = "授權發布", "authorize"
        login = f'<button class="account-login" name="action" value="{action}">{icon("link", 15)}{label}</button>'
        if mode == "browser" and platform in REQUIRES_PERMISSION and not account.get("permitted"):
            login = (f'<a href="{_link(cid, edit=aid, **task)}">確認本機登入許可</a>'
                     '<button name="action" value="authorize">授權發布</button>')
        if mode == "zernio":
            login = '<button name="action" value="authorize">改用官方授權</button>'
            if platform in REQUIRES_PERMISSION:
                login += '<label><input type="checkbox" name="browser_permit" value="1">已獲 YouTube 書面許可</label>'
            if platform in direct.BROWSER_AUTO:
                login += '<button class="account-login" name="action" value="local_login">改用本機登入</button>'
        if mode == "browser" and direct.method(platform) == "webhook":
            login = f'<a href="{_link(cid, new=1, platform=platform, **task)}">連結發布服務</a>'
    forget = "並移除這部電腦上保存的授權，" if mode == "api" else ""
    toggle = ('<button name="action" value="enable">啟用</button>' if state == "disabled"
              else f'<button name="action" value="disable" data-sw-confirm="停用「{alias}」會停止此帳號的發布，{forget}'
                   f'重新啟用後需要再次登入或授權。發布紀錄會保留。" data-sw-ok="停用帳號" data-sw-danger>停用</button>')
    edit = f'<a href="{_link(cid, edit=aid, **task)}">編輯</a>' if mode != "zernio" else ""
    actions = (f'<form action="/accounts" method="post" aria-label="管理 {alias}">'
               f'{_hidden(client=cid, csrf=csrf, account_id=aid, version=account["version"], **task)}{login}'
               f'{edit}{toggle}</form>')
    if state == "waiting":
        actions = '<span class="muted">登入進行中</span>'
    elif account.get("pending_task"):
        receipt = _link(cid, "/plan/publish", task=account["pending_task"])
        actions = f'<a href="{receipt}">查看發布進度 {icon("chevron", 13)}</a>'
    return (
        f'<tr data-platform="{escape(platform)}" data-state="{escape(state)}">'
        f'<td><strong>{alias}</strong><small>{identity}</small></td>'
        f'<td>{escape(PLATFORMS.get(platform, platform))} <span class="account-mode">{connection}</span>'
        f'<small>{details}</small></td><td><span class="st {style}">{status}</span><small>{message}</small></td>'
        f'<td><span class="num">{int(account["post_count"])} 篇</span>{latest}</td>'
        f'<td>{actions}</td></tr>'
    )


def _waiting_account(cid, csrf, account, task):
    platform = account["platform"]
    title = f'{PLATFORMS[platform]} · {account["alias"]}'
    detail = "正在等候發布系統回覆，這裡會自動更新連結狀態。"
    confirm = ""
    if account["mode"] == "api":
        detail = "請在授權頁面允許發文。若已關閉授權頁面，取消後即可重新登入。"
        confirm = (f'<form method="post" action="/accounts" aria-label="取消授權 {escape(title)}">'
                   f'{_hidden(client=cid, csrf=csrf, account_id=account["id"], version=account["version"], **task)}'
                   '<button name="action" value="cancel_oauth">取消登入</button></form>')
    if account["mode"] == "browser":
        detail = BROWSER_PLATFORMS[platform]["login_hint"]
        if platform not in direct.BROWSER_AUTO and account.get("allow_confirm"):
            detail += " 若未自動辨識身分，請在原站登入後手動確認。只有驗證身分後才能自動發布。"
            confirm = (
                f'<form method="post" action="/accounts" aria-label="確認登入 {escape(title)}">'
                f'{_hidden(client=cid, csrf=csrf, account_id=account["id"], version=account["version"], **task)}'
                '<button class="primary" name="action" value="confirm">我已完成登入</button></form>'
            )
    return (
        f'<div class="account-wait-row">{icon("clock", 20)}<div>'
        f'<strong>等待「{escape(title)}」登入</strong><p>{escape(detail)}</p></div>{confirm}</div>'
    )


def _login_notice(app, cid, accounts, login, task):
    selected = next((a for a in accounts if str(a["id"]) == str(login)), None)
    waiting = [a for a in accounts if a["state"] == "waiting"]
    if not waiting:
        if selected and selected["state"] == "connected":
            if _manual(selected):
                return _notice(f'「{selected["alias"]}」已手動確認登入。請重新核對身分後再發布。')
            if not task and not selected.get("pending_task") and supports_tag(selected):
                action = f' <a href="{_link(cid, write=selected["id"])}">選關鍵字並撰寫 {icon("chevron", 13)}</a>'
                return _notice(f'「{selected["alias"]}」已連結。', action=action)
            return _notice(f'「{selected["alias"]}」已連結，可以到壓制任務選擇這個帳號。')
        if selected and selected["state"] == "failed":
            return _notice(f'「{selected["alias"]}」登入失敗。{selected.get("message") or "請重新登入。"}', True)
        return ""
    waiting.sort(key=lambda account: account != selected)
    refresh = _link(cid, login=waiting[0]["id"], **task)
    rows = "".join(_waiting_account(cid, app.publisher.csrf, account, task) for account in waiting)
    return (
        f'<div class="account-wait" role="status" data-revision="{escape(str(app.accounts.revision(cid)))}" '
        f'data-status="{_link(cid, "/accounts/status")}" data-refresh="{refresh}">{rows}</div>'
    )


def _directory(app, client, accounts, login, notice, task):
    cid = client["id"]
    add_url = _link(cid, new=1, **task)
    switch = "".join(f'<a href="{_link(c["id"])}"{" class=on" if c["id"] == cid else ""}>{escape(c["name"])}</a>'
                     for c in app.cfg.clients)
    connected = sum(a["state"] == "connected" for a in accounts)
    heading = (
        '<header class="page-heading account-heading"><div><h1>媒體帳號</h1>'
        f'<p>共 {len(accounts)} 個帳號，{connected} 個已連結。'
        f'<a href="{_link(cid, "/plan")}#tasks">前往壓制任務 {icon("chevron", 14)}</a>　'
        f'<a href="{_link(cid, apps="facebook", **task)}">平台應用程式</a>　'
        f'<a href="{_link(cid, "/domains", tab="sites")}">連結 WordPress</a></p></div>'
        f'<div class="account-tools"><details class="pop pick"><summary>{icon("clients", 16)}'
        f'<span>{escape(client["name"])}</span>{icon("down", 14)}</summary><nav class="popup" aria-label="切換客戶">{switch}</nav></details>'
        f'<a class="btn primary" href="{add_url}">{icon("plus", 16)}新增媒體帳號</a></div></header>{notice}'
    )
    if not accounts:
        label = "新增任務所需帳號" if task else "選擇媒體平台"
        first = f'<a class="btn" href="{add_url}">{icon("plus", 16)}{label}</a>'
        return heading + (
            f'<section class="card account-empty">{icon("clients", 32)}<h2>連結第一個媒體帳號</h2>'
            '<p>選擇平台，使用本機 Chrome 登入。連結後可在這裡撰寫、發布並查看排名。</p>'
            f'{first}</section>'
        )
    rows = "".join(_row(cid, app.publisher.csrf, a, task) for a in accounts)
    return heading + _login_notice(app, cid, accounts, login, task) + (
        f'<section class="card account-list" data-client="{escape(cid)}"><div class="account-filter">'
        f'<label>{icon("search", 16)}<input id="account-search" type="search" placeholder="搜尋名稱、身分或沙龍" aria-label="搜尋帳號"></label>'
        f'<select aria-label="篩選平台" id="account-platform"><option value="">全部平台</option>{_options(PLATFORMS)}</select>'
        f'<select aria-label="篩選狀態" id="account-state"><option value="">全部狀態</option>{_options(STATES)}</select>'
        f'<output aria-live="polite">顯示 {len(accounts)} 筆</output></div>'
        '<table aria-label="媒體帳號清單"><thead><tr><th>帳號別名與身分</th><th>平台與發布位置</th>'
        f'<th>登入狀態</th><th>已發布</th><th>操作</th></tr></thead><tbody>{rows}</tbody></table>'
        '<div class="account-empty" hidden><p>沒有符合條件的帳號。</p><button type="button">清除篩選</button></div></section>'
    )


def render(app, q: dict, error="", form=None) -> bytes:
    clients = app.cfg.clients
    form = form or {}
    cid = form.get("client") or q.get("client") or (clients[0]["id"] if clients else "")
    client = next((c for c in clients if c["id"] == cid), None)
    if not client:
        text = "找不到指定的客戶。" if clients else "請先建立客戶，再新增媒體帳號。"
        body = (f'<h1>媒體帳號</h1><section class="card account-empty"><p>{text}</p>'
                '<a class="btn" href="/clients">客戶與關鍵字</a></section>')
    else:
        task = {}
        update = False
        defaults = {"platform": q.get("platform", "vocus")}
        raw = str(form.get("task") or q.get("task", ""))
        if raw.isdecimal() and len(raw) <= 18:
            target = app.planner.get(int(raw))
            if target and target["client_id"] == cid:
                task["task"] = target["id"]
                update = target.get("kind") == "boost"
                if target.get("platform") and not q.get("platform"):
                    defaults["platform"] = target["platform"]
        accounts = app.accounts.list(cid)
        notice = _notice(error or q.get("msg", ""), bool(error))
        edit = form.get("account_id") if form.get("action") == "edit" else q.get("edit")
        account = next((a for a in accounts if str(a["id"]) == str(edit) and a["mode"] != "zernio"), None)
        write = form.get("account_id") if form.get("action") == "compose" else q.get("write")
        author = next((a for a in accounts if str(a["id"]) == str(write) and a["state"] == "connected"), None)
        apps = form.get("platform") if form.get("action") == "configure_app" else q.get("apps")
        if apps:
            body = _apps(app, cid, accounts, apps, form.get("account_id") or q.get("resume"), notice, task)
        elif author and not author.get("manual") and not author.get("pending_task"):
            body = _compose(client, app.publisher.csrf, author, notice, form)
        elif account or q.get("new") or form.get("action") == "create":
            body = _editor(client, app.publisher.csrf, account, form or defaults, notice, task, update)
        else:
            if edit and not error:
                notice = _notice("找不到指定的媒體帳號。", True)
            if write and not error:
                notice = _notice("此帳號目前無法撰寫。請確認登入狀態與待確認的發布工作。", True)
            login = form.get("account_id") if form.get("action") == "confirm" else q.get("login")
            body = _directory(app, client, accounts, login, notice, task)
        if task:
            body = (f'<a class="account-back" href="{_link(cid, "/plan/publish", **task)}">'
                    f'{icon("arrow-left", 16)}返回文章編輯器</a>') + body
    return document("媒體帳號", body, active="accounts", client_id=cid if client else "",
                    css=(STATIC / "accounts.css").read_text(encoding="utf-8"),
                    js=(STATIC / "accounts.js").read_text(encoding="utf-8")).encode("utf-8")
