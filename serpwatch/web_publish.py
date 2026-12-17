"""發布設定、文章編輯器與回執畫面。"""
from __future__ import annotations

import secrets
from html import escape
from urllib.parse import urlencode, urlsplit

from . import direct
from .accounts import choice, compatible, label
from .config import ConfigChangedError, active_keywords
from .effects import render_effects
from .media_platforms import browser_destination
from .publication_tags import supports_tag, valid_tag
from .publish_settings import get_channel, save_channel, optional_channel
from .publishing import LABELS, blocked_reason, publication, task_revision
from .ui import STATIC, document, icon
from .web_plan import PLATFORM_NAME, _hidden, plan_url, publish_url

EDITOR = "/plan/publish"
SETTINGS = EDITOR + "/settings"


def post(publisher, path, form):
    if not secrets.compare_digest(form.get("csrf", "").encode(), publisher.csrf.encode()):
        raise ConfigChangedError("頁面已過期，請重新開啟後再試。")
    client, tid, case = form.get("client"), form.get("task"), form.get("case_id")
    if path == SETTINGS:
        with publisher.app.lock:
            publisher.app.refresh_config()
            if not publisher.context(form, settings=True):
                return None
            save_channel(publisher.app.cfg, client, form)
        return publish_url(client, tid, case, settings=not tid) + "&saved=1"
    setup = form.get("action") == "configure"
    manage = form.get("action") in ("accounts", "add_account")
    if not publisher.submit(dict(form, action="draft") if setup or manage else form):
        return None
    if manage:
        with publisher.app.lock:
            task = publisher.planner.get(int(tid))
        return _account_link(task, form.get("action") == "add_account")
    return publish_url(client, tid, case, settings=setup)


def _channel_form(channel, hidden):
    endpoint, token, callback = channel["endpoint"], channel["token"], channel["callback_base"]
    current = escape(urlsplit(endpoint).netloc) if endpoint else "尚未設定"
    placeholder = "留空保留現有網址" if endpoint else "https://example.com/webhooks/publish"
    token_hint = "已設定，留空保留" if token else "如有需要，僅填入權杖本身"
    clear = ('<label class="clear-token"><input type="checkbox" name="clear_token" value="1">清除現有權杖</label>'
             if token else "")
    disconnect = (
        f'<details class="detach"><summary>中斷連線</summary><form method="post" action="{SETTINGS}">{hidden}'
        '<p>移除這位客戶的 Webhook 與權杖，保留所有草稿及發布紀錄。</p>'
        '<button name="action" value="disconnect">確認移除設定</button></form></details>'
    ) if endpoint else ""
    return (
        f'<section class="card compose"><h2>發布 Webhook</h2><p class="sub">目前目的地　{current}</p>'
        f'<form method="post" action="{SETTINGS}" autocomplete="off">{hidden}'
        f'<label for="endpoint">Webhook 網址</label><input id="endpoint" name="endpoint" type="password" '
        f'autocomplete="new-password" placeholder="{placeholder}" {"" if endpoint else "required"}>'
        '<small>使用 HTTPS。本機流程可填 http://127.0.0.1 加上連接埠與路徑。</small>'
        '<label for="token">Bearer 權杖<span>選填</span></label>'
        f'<input type="password" autocomplete="new-password" name="token" id="token" placeholder="{token_hint}">{clear}'
        '<label for="callback">回呼基底網址<span>非同步發布時使用</span></label>'
        f'<input id="callback" type="url" name="callback_base" value="{escape(callback)}" placeholder="https://hooks.example.com">'
        '<small>流程若直接回傳文章網址，請留空。若需回呼，只轉送 POST /publish/callback 到本機工作台。</small>'
        '<div class="pub-controls"><button class="primary" name="action" value="save">儲存設定</button></div></form>'
        f'{disconnect}</section>'
        '<aside class="card pub-info"><h2>串接方式</h2>'
        '<p>已在「媒體帳號」授權自動發布的帳號可直接使用。若要串接外部發布系統，請在這裡設定 Webhook。</p>'
        '<p>每位客戶使用獨立的發布流程。由你的流程依平台選擇已授權的帳號，完成發文或更新。</p>'
        '<details><summary>媒體帳號授權</summary><p>建立 Webhook 帳號時，端點須支援 '
        '<code>account.connect</code>。依客戶、平台與 external_id 核對帳號，回傳</p>'
        '<pre>{"status":"connected","external_id":"editor-1","identity":"品牌編輯"}</pre>'
        '<p>需要授權時回傳 login_required、相同的 external_id 及同源 login_url。'
        '發布時請核對 account_id、external_id 與 identity，無權限時拒絕發文。</p></details>'
        '<h3>送出內容</h3><p>以 POST 傳送 JSON。請以 <code>request_id</code> 去重，'
        '依 <code>operation</code> 區分新增與更新。</p>'
        '<details><summary>查看請求範例</summary><pre>{\n  "event": "task.publish",\n  "request_id": "唯一請求代號",'
        '\n  "client_id": "brand-a",\n  "client_name": "品牌",\n  "task_id": 7,\n  "platform": "vocus",'
        '\n  "keyword": "品牌",\n  "operation": "create",\n  "target_url": "",\n  "title": "文章標題",\n  "content": "正文"\n}</pre></details>'
        '<h3>發布成功</h3><pre>{"status":"published",\n "url":"https://example.com/post/7"}</pre>'
        '<p>非同步流程可先回傳 HTTP 202，再使用 <code>callback_token</code> 作為 Bearer 權杖，'
        '向 <code>callback_url</code> 回傳同一份結果及 <code>request_id</code>。</p>'
        '<p class="sub">網址與權杖以明文儲存在本機資料目錄的 publish-settings.json，僅檔案擁有者可讀寫。儲存設定不會發文。</p></aside>'
    )


def _receipt(record, hidden, waiting, original=""):
    state = record["state"]
    info = escape(record["message"]) or ("正在發布，收到平台回覆後會自動更新。" if waiting else "正在等待發布結果。")
    body = f'<div class="pub-notice {state}">{info}</div>'
    if state in ("published", "uploaded"):
        url = escape(record["result_url"])
        body += f'<a class="published-url" target="_blank" rel="noopener noreferrer" href="{url}">{url} {icon("up-right",15)}</a>'
        if state == "published" and not record["synced"]:
            body += (f'<form method="post" action="{EDITOR}">{hidden}<p>已發布，但本機追蹤尚未更新。這項操作不會重新發文。</p>'
                     '<button name="action" value="sync">更新本機追蹤</button></form>')
    elif state == "pending" and not waiting:
        body += (
            '<details class="resolution"><summary>核對發布結果</summary>'
            '<p>平台仍在處理時請等候回覆。若已發布，請核對帳號和公開網址。只有確認未發布時才解除鎖定，以免重複發送。</p>'
            f'<form method="post" action="{EDITOR}">{hidden}'
            '<label for="result-url">公開內容網址</label><input type="url" id="result-url" name="result_url" required '
            f'placeholder="{escape(original or "https://…")}">'
            '<label class="clear-token"><input type="checkbox" name="checked" value="1" required>我已核對發布紀錄</label>'
            '<div class="pub-controls"><button name="action" value="resolve">確認上線</button>'
            '<button formnovalidate name="action" value="not_sent">確認未發布，解除鎖定</button></div></form></details>'
        )
    return body


def _instructions(account, task):
    caption = "立即更新" if task["kind"] == "boost" else "立即發布"
    if not account:
        return caption, "請選擇已授權的帳號，確認發布對象。"
    if account["mode"] == "zernio":
        return caption, "舊版代發已停用，請到媒體帳號重新登入。"
    if account["mode"] == "api":
        return caption, direct.HINTS[account["platform"]]
    if account["mode"] == "browser":
        if account["platform"] not in ("vocus", "pixnet"):
            return caption, direct.BROWSER_PLATFORMS[account["platform"]]["hint"]
        return caption, "系統會在背景核對帳號，建立並發布公開文章。"
    return caption, "透過此客戶的 Webhook 自動送至已授權帳號。"


def _destination(account, host):
    if account["mode"] == "zernio":
        return "舊版連線已停用"
    if account["mode"] == "api":
        return direct.destination(account["platform"])
    return browser_destination(account["platform"]) if account["mode"] == "browser" else host


def _account_link(task, add=False):
    args = dict(client=task["client_id"], task=task["id"])
    if add:
        args.update(new=1, platform=task["platform"] or "vocus")
    return "/accounts?" + urlencode(args)


def _selector(task, record, form, accounts, host):
    options = [a for a in accounts if compatible(a, task)]
    connected = [a for a in options if a["state"] == "connected" and not a["pending_task"]]
    active = next((a for a in options if a["id"] == record.get("account_id")), None)
    if "account_id" in form:
        active = next((a for a in options if choice(a) == form["account_id"]), None)
    elif active and record["account_label"] != label(active):
        active = None
    elif not record.get("account_id") and len(connected) == 1 and task["platform"]:
        active = connected[0]
    extra = "accounts" if options else "add_account"
    link = escape(_account_link(task, not options))
    action = f'<a data-setup="{extra}" href="{link}">{"管理帳號" if options else "新增並登入"}</a>'
    caption = '<label for="account">發布帳號</label>' if options else '<strong>發布帳號</strong>'
    field = f'<div class="account-caption">{caption}{action}</div>'
    if not options:
        if host:
            text, reason = "使用此客戶的預設 Webhook", ""
        else:
            text = "尚未連結可發布的帳號"
            reason = "選「新增並登入」連結帳號，或先儲存草稿。"
        field += f'<div class="account-empty-target" id="account">{escape(text)}</div>'
        return field, reason, None, False
    selected = active and active["state"] == "connected" and not active["pending_task"]
    field += ('<select name="account_id" id="account" required>'
              '<option value="">請選擇已連結的帳號</option>')
    for a in options:
        destination = _destination(a, host)
        caption, hint = _instructions(a, task)
        enabled = a["state"] == "connected" and not a["pending_task"]
        name = PLATFORM_NAME[a["platform"]]
        desc = " · ".join(filter(None, (a["alias"], a["salon"] or a["external_id"], a["category"])))
        if not task["platform"]:
            desc = name + " · " + desc
        if a["pending_task"]:
            desc += "（等待發布確認）"
        elif not enabled:
            desc += "（" + {"disabled": "已停用", "waiting": "登入中"}.get(a["state"], "未登入") + "）"
        api = _media_kind(a)
        tag_mode = a["platform"] if supports_tag(a) else ""
        field += (f'<option value="{choice(a)}" data-label="{escape(label(a))}" data-host="{escape(destination)}" '
                  f'data-api="{escape(api)}" data-tag-mode="{escape(tag_mode)}" '
                  f'data-caption="{escape(caption)}" data-hint="{escape(hint)}" '
                  f'data-platform="{escape(name)}"{" selected" if a == active and enabled else ""}'
                  f'{"" if enabled else " disabled"}>{escape(desc)}</option>')
    field += '</select>'
    reason = "" if selected else "請選擇已連結的發布帳號。" if connected else "請先到「管理帳號」完成發布授權。"
    if not connected and any(a["pending_task"] for a in options):
        reason = "此帳號有待確認的文章，請到「管理帳號」查看發布進度。"
    return field, reason, active if selected else None, True


def _media_kind(account):
    if account and account["mode"] == "api":
        return account["platform"]
    if account and account["mode"] == "browser" and account["platform"] == "instagram":
        return "photo"
    return ""


def _media_fields(accounts, task, active, form, record):
    platforms = {_media_kind(a) for a in accounts if compatible(a, task)}
    selected = _media_kind(active)

    def group(platform):
        attrs = "" if selected == platform else " hidden disabled"
        return f'<fieldset class="publish-media" data-media="{platform}"{attrs}>'

    def select(key, caption, values):
        value = form.get(key, record.get(key, values[0][0]))
        options = "".join(f'<option value="{v}"{" selected" if v == value else ""}>{text}</option>'
                          for v, text in values)
        return f'<div><label for="{key}">{caption}</label><select id="{key}" name="{key}">{options}</select></div>'

    fields = ""
    if "photo" in platforms:
        fields += (group("photo") +
                   '<legend>Instagram 圖片</legend><label for="photo">本機 JPEG 圖片<span>最高 8 MiB</span></label>'
                   '<input id="photo" name="image" type="file" accept="image/jpeg,.jpg,.jpeg" required aria-describedby="photo-note">'
                   '<small id="photo-note">圖片由本機 Chrome 直接傳至 Instagram。草稿只儲存文字，發布前請重新選擇圖片。</small></fieldset>')
    if "instagram" in platforms:
        url = escape(form.get("media_url", record.get("media_url") or ""))
        fields += (group("instagram") +
                   '<legend>Instagram 圖片</legend><label for="media-url">公開 JPEG 圖片網址</label>'
                   f'<input id="media-url" name="media_url" type="url" value="{url}" required maxlength="4096" pattern="https://.+" '
                   'placeholder="https://example.com/photo.jpg" aria-describedby="image-note">'
                   '<small id="image-note">請提供免登入、以 .jpg 或 .jpeg 結尾的 HTTPS 圖片網址。</small></fieldset>')
    if "youtube" in platforms:
        privacy = select("video_privacy", "影片可見範圍", (("public", "公開"), ("unlisted", "不公開"), ("private", "私人")))
        choices = (("", "未指定"), ("1", "是"), ("0", "否"))
        audience = select("made_for_kids", "是否為兒童打造", choices)
        altered = select("contains_synthetic_media", "含有經修改或合成的內容", choices)
        fields += (group("youtube") +
                   '<legend>YouTube 影片</legend><label for="video">影片檔案<span>最高 1 GiB</span></label>'
                   '<input id="video" name="video" type="file" accept=".mp4,.mov,.webm" required aria-describedby="video-note">'
                   '<small id="video-note">支援 MP4、MOV、WebM。草稿只保留文字，發布前請重新選擇檔案和影片設定。</small>'
                   f'<div class="video-settings">{privacy}{audience}{altered}</div>'
                   '<small>只有公開影片會追蹤成效。不公開或私人影片不會啟用追蹤。</small>'
                   '<label class="clear-token"><input type="checkbox" name="video_confirm" value="1" required>'
                   '我確認影片符合 <a href="https://www.youtube.com/howyoutubeworks/community-guidelines/" '
                   'target="_blank" rel="noreferrer">YouTube 社群規範</a></label></fieldset>')
    return fields


def _tag_field(client, task, accounts, active, record, form):
    if task["kind"] != "new" or not any(compatible(a, task) and supports_tag(a) for a in accounts):
        return ""
    mode = active["platform"] if supports_tag(active) else ""
    words = [w for w in active_keywords(client) if valid_tag(w)]
    # 已取消的選擇在驗證失敗、重畫編輯器時不能重新套用。
    selected = (form.get("public_tag", "") if form else record.get("public_tag", "")) if mode else ""
    paused = bool(selected and selected not in words)
    stale = ('<small class="tag-warning">上次選擇的標籤已停用或無法使用，請重新選擇。</small>'
             if paused else "")
    choices = "".join(f'<option value="{escape(w)}"{" selected" if w == selected else ""}>{escape(w)}</option>'
                      for w in words)
    hint = ("發佈時會在圖片說明末尾加上 #標籤，已有相同標籤時不重複加入。" if mode == "instagram" else
            "發佈時會填入方格子的文章關鍵字欄，無法確認標籤時停止送出。")
    if not words:
        stale += (f'<small>目前沒有可用的標籤。可到 <a href="/clients?{escape(urlencode(dict(client=client["id"])))}">'
                  '客戶與關鍵字</a> 加入 1 至 30 個字、數字或底線組成的詞。</small>')
    return (f'<fieldset class="publish-media publish-tag" data-tag-field{"" if mode else " hidden disabled"}>'
            '<legend>公開標籤</legend><label for="public-tag">選擇與這篇作品相關的關鍵字<span>選填一個</span></label>'
            f'<select name="public_tag" id="public-tag" aria-describedby="tag-note">'
            f'<option value="">不加標籤，僅追蹤排名</option>{choices}</select>{stale}'
            f'<small id="tag-note" aria-live="polite">{hint}</small></fieldset>')


def _editor(task, record, channel, hidden, settings_link, form, waiting, accounts, client):
    state = record["state"]
    locked = state in ("pending", "published", "uploaded")
    headline = escape(form.get("headline", record["headline"]) if not locked else record["headline"])
    content = escape(form.get("content", record["content"]) if not locked else record["content"])
    platform = PLATFORM_NAME.get(task["platform"], task["platform"])
    default_platform = escape(platform or "待選擇")
    update = task["kind"] == "boost"
    target = f'<dt>原始網址</dt><dd>{escape(task["url"])}</dd>' if update and not locked else ""
    host = record["destination"] if locked else urlsplit(channel["endpoint"]).netloc
    identity = record.get("account_label", "")
    if not locked:
        selector, needs_account, active, has_accounts = _selector(task, record, form, accounts, host)
        identity = label(active) if active else ""
        if active:
            platform = PLATFORM_NAME[active["platform"]]
            host = _destination(active, host)
        elif has_accounts:
            host = "待選擇"
    elif not platform:
        platform = next((PLATFORM_NAME[a["platform"]] for a in accounts if record.get("account_id") == a["id"]), "")
    if locked:
        tag_summary = f'<dt>送出標籤</dt><dd>{escape(record["public_tag"])}</dd>' if record.get("public_tag") else ""
    else:
        tag_summary = '<dt data-tag-title hidden>公開標籤</dt><dd data-tag-value hidden></dd>'
    details = (
        '<aside class="card pub-info"><h2>發布對象</h2><dl>'
        f'<dt>平台</dt><dd data-platform data-fallback="{default_platform}">{escape(platform or ("依 Webhook 預設" if host and host != "待選擇" else "待選擇"))}</dd>'
        f'<dt>帳號</dt><dd data-label>{escape(identity or ("預設流程" if host and host != "待選擇" else "待選擇"))}</dd>'
        f'<dt>操作</dt><dd>{"更新既有頁面" if update else "新增文章"}</dd>{target}'
        f'<dt>追蹤關鍵字</dt><dd>{escape(task["keyword"] or "所有啟用中的關鍵字")}</dd>{tag_summary}'
        f'<dt>發布方式</dt><dd data-host>{escape(host or "尚未設定")}</dd></dl>'
    )
    if record.get("request_id"):
        details += f'<p>請求代號</p><code>{escape(record["request_id"])}</code>'
    if not locked:
        caption, hint = _instructions(active, task)
        if not has_accounts and host:
            caption, hint = _instructions({"platform": task["platform"], "mode": "webhook"}, task)
        details += (f'<p data-publish-hint>{escape(hint)}</p>'
                    '<p>取得公開網址後自動追蹤成效，排名會在下次監控時更新。</p>'
                    f'<details><summary>進階設定</summary><a class="btn" data-setup="configure" href="{settings_link}">'
                    f'{icon("link",16)}Webhook 設定</a></details>')
    details += '</aside>'
    status = "發布中" if waiting and state == "pending" else LABELS.get(state, "尚未儲存")
    stamp = escape(record.get("updated_at", "")[:16].replace("T", " "))
    heading = f'<header><h2>發布內容</h2><span>{stamp}</span><b class="chip pub-{state}">{status}</b></header>'
    if locked:
        watch = f' data-watch="{record["version"]}"' if state == "pending" else ""
        receipt = _receipt(record, hidden, waiting, task["url"] if update else "")
        return (f'<section class="card compose"{watch}>{heading}{receipt}'
                f'<article><h3>{headline}</h3><p>{content}</p></article></section>' + details)
    reason = blocked_reason(task)
    notice = f'<div class="pub-notice">{escape(reason)}</div>' if reason else ""
    if state == "failed":
        notice += f'<div class="pub-notice failed">{escape(record["message"])}</div>'
    media = _media_fields(accounts, task, active, form, record)
    tag_field = _tag_field(client, task, accounts, active, record, form)
    encoding = ' formenctype="multipart/form-data"' if _media_kind(active) in ("photo", "youtube") else ""
    return (
        f'<section class="card compose">{heading}{notice}'
        f'<form id="compose" method="post" action="{EDITOR}">{hidden}{selector}'
        f'<small data-need-account{"" if needs_account else " hidden"}>{escape(needs_account or "請選擇已連結的發布帳號。")}</small>'
        f'<label for="headline">標題</label><input id="headline" name="headline" value="{headline}" required placeholder="輸入要發布的標題">'
        '<label for="content-text">正文</label>'
        f'<textarea id="content-text" name="content" rows="7" placeholder="撰寫貼文內容或影片說明…" required>{content}</textarea>{tag_field}{media}'
        '<div class="pub-controls"><output aria-live="polite"></output>'
        '<button name="action" value="draft" formnovalidate>儲存草稿</button>'
        f'<button name="action" value="publish" class="primary"{encoding} data-blocked="{int(bool(reason))}" '
        f'{("disabled" if reason or needs_account else "")}>{icon("send",16)}<span data-caption>{caption}</span></button></div>'
        '<button hidden name="action" value="accounts" formnovalidate>儲存並管理帳號</button>'
        '<button hidden name="action" value="add_account" formnovalidate>儲存並新增帳號</button>'
        '<button hidden name="action" value="configure" formnovalidate>儲存並設定</button></form></section>' + details
    )


def render(publisher, path, params, error="", form=None):
    settings = path == SETTINGS
    ctx = publisher.context(params, settings=settings)
    if not ctx:
        return None
    client, task = ctx
    cid, tid, case = client["id"], params.get("task"), params.get("case_id")
    channel = (get_channel if settings else optional_channel)(publisher.app.cfg, cid)
    fields = {k: params[k] for k in ("client", "task", "case_id") if k in params}
    hidden = _hidden(**fields, csrf=publisher.csrf)
    back = plan_url(cid, case) + ("#task-" + tid if tid else "#tasks")
    back_label = "壓制任務"
    if settings:
        if task:
            back, back_label = publish_url(cid, tid, case), "發布內容"
        title = "發布設定"
        body = _channel_form(channel, hidden + _hidden(rev=channel["rev"]))
    else:
        record = publication(publisher.planner, task["id"])
        title = "發布結果" if record["state"] in ("published", "uploaded") else "撰寫與發布"
        hidden += _hidden(version=record["version"], task_rev=task_revision(task), channel_rev=channel["rev"])
        setup = escape(publish_url(cid, tid, case, settings=True))
        rid = record.get("request_id")
        body = _editor(task, record, channel, hidden, setup, form or {}, rid in publisher.inflight,
                       publisher.app.accounts.list(cid), client)
        body += render_effects(publisher.planner, task, record)
    description = escape(client["name"]) + (f'　·　任務 #{tid}　{escape(task["title"])}' if task else "")
    notice = ""
    if error:
        notice = f'<p class="pub-notice failed" role="alert">{escape(error)}</p>'
    elif params.get("saved"):
        notice = '<p class="pub-notice published" role="status">發布設定已更新。</p>'
    body = (f'<a class="pub-back" href="{escape(back)}">{icon("arrow-left",16)}{back_label}</a>'
            f'<div class="page-heading"><div><h1>{title}</h1><p>{description}</p></div></div>'
            f'{notice}<div class="publish-grid">{body}</div>')
    return document(title, body, "plan", "".join((STATIC / f"{name}.css").read_text(encoding="utf-8")
                                                for name in ("publish", "effects")),
                    (STATIC / "publish.js").read_text(encoding="utf-8"), client_id=cid).encode("utf-8")

