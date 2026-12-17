"""客戶名冊、客戶表單與批次關鍵字管理。"""
from __future__ import annotations

import json
import shlex
from html import escape
from urllib.parse import urlencode

from .client_settings import revision
from .config import ROOT, Config, active_keywords
from .store import Store
from .ui import icon


def _link(cid: str, path: str = "/clients", **params: str) -> str:
    return escape(path + "?" + urlencode({"client": cid, **params}))


def _fields(client: dict, action: str) -> str:
    return (f'<input type="hidden" name="client" value="{escape(client["id"])}">'
            f'<input type="hidden" name="rev" value="{revision(client)}">'
            f'<input type="hidden" name="action" value="{action}">')


def _input_words(value: str, creating: bool, guide: str = "") -> str:
    rows = 8 if creating else 2
    required = "" if creating else " required"
    return (
        f'<label for="words">{"監控關鍵字" if creating else "新增關鍵字"}'
        f'{"<small>選填</small>" if creating else ""}</label>{guide}'
        '<p class="hint" id="word-hint">可直接貼上試算表，每行一組或用逗號分隔。詞組內的空格會保留。</p>'
        f'<textarea id="words" name="keywords" rows="{rows}" aria-describedby="word-hint" '
        f'placeholder="品牌名稱&#10;品牌名稱 評價"{required}>{escape(value)}</textarea>'
        '<div class="word-footer"><output id="word-preview" for="words" aria-live="polite">自動略過空白與重複項目</output>'
        + ('' if creating else f'<button class="primary">{icon("plus",16)}加入監控</button>')
        + '</div>'
    )


def _editor(client: dict | None, form: dict) -> str:
    creating = client is None
    client = client or {}
    title = "新增客戶" if creating else "編輯客戶"
    back = "/clients" if creating else _link(client["id"])
    name = form.get("name", client.get("name", ""))
    domains = form.get("owned_domains", "\n".join(client.get("owned_domains", [])))
    if creating:
        fields = '<input type="hidden" name="action" value="create">'
        identifier = (
            '<label for="new-id">客戶代號<small>選填</small></label>'
            f'<input id="new-id" name="new_id" placeholder="留空自動產生" value="{escape(form.get("new_id",""))}" maxlength="64">'
            '<p class="hint">英數字開頭，可搭配 - 和 _。建立後代號固定。</p>'
        )
        words = f'<div class="editor-words">{_input_words(form.get("keywords",""), True)}</div>'
    else:
        fields = _fields(client, "edit")
        identifier = f'<p class="hint">客戶代號　{escape(client["id"])}（固定）</p>'
        words = ""
    return (
        f'<a class="back-clients" href="{back}">{icon("arrow-left",16)}客戶與關鍵字</a>'
        f'<h1>{title}</h1><form method="post" action="/clients" class="card client-editor">{fields}'
        f'<div class="editor-grid"><div><label for="client-name">客戶名稱</label>'
        f'<input id="client-name" name="name" value="{escape(name)}" placeholder="輸入品牌、公司或個人名稱" required>'
        f'{identifier}<label for="owned">自有網域或網址<small>選填</small></label>'
        '<textarea id="owned" name="owned_domains" rows="3" placeholder="brand.com.tw&#10;facebook.com/brand">'
        f'{escape(domains)}</textarea><p class="hint">每行填一個網域或社群頁面。符合的搜尋結果會標為可控。</p>'
        f'</div>{words}</div><div class="editor-buttons"><p class="hint">儲存不會抓取排名或使用 API 額度。</p>'
        f'<a class="btn" href="{back}">取消</a><button class="primary">{icon("check",16)}'
        f'{"建立客戶" if creating else "儲存變更"}</button></div></form>'
    )


def _directory(clients: list, cid: str) -> str:
    items = []
    for client in clients:
        key, name = client["id"], escape(client["name"])
        current = ' aria-current="page"' if key == cid else ""
        items.append(
            f'<a href="{_link(key)}"{current} data-id="{escape(key)}"><span>{name}</span>'
            f'<b title="監控中的關鍵字數量">{len(active_keywords(client))}</b></a>'
        )
    return (
        f'<nav class="card directory" aria-label="客戶清單"><h2>客戶清單<span>{len(clients)}</span></h2>'
        f'<label class="find">{icon("search",16)}<input type="search" id="client-filter" aria-label="搜尋客戶" placeholder="搜尋客戶" title="搜尋名稱或代號"></label>'
        f'<div class="directory-list">{"".join(items)}<p class="hint" hidden>找不到符合的客戶</p></div></nav>'
    )


def _fetch_guide(cfg: Config, cid: str, count: int) -> str:
    if not count:
        return ""
    args = ["python3", "-m", "serpwatch"]
    if cfg.path != ROOT / "clients.json":
        args.extend(["--config", str(cfg.path)])
    command = shlex.join(args + ["fetch", "--client", cid])
    calls = ((cfg.depth + 9) // 10 + int(bool(cfg.settings["autocomplete"]))) * count
    return (
        f'<details class="fetch-guide"><summary>{icon("help",16)}如何抓取排名？{icon("down",14)}</summary>'
        f'<p>在專案目錄的終端機執行下方指令，抓取這位客戶的 {count} 個關鍵字，並依通知設定發送提醒。'
        f'依目前設定估計會用到 {calls} 次 SerpAPI 查詢，實際用量視搜尋結果而定。</p>'
        '<div><textarea readonly aria-label="抓取指令" rows="2" id="fetch-cmd">'
        f'{escape(command)}</textarea><button type="button" data-copy="fetch-cmd">複製</button></div></details>'
    )


def _word_list(client: dict, words: list, last: dict, paused: bool, visible: bool) -> str:
    action, label, glyph = ("resume", "恢復", "play") if paused else ("pause", "暫停", "pause")
    state = "paused" if paused else "active"
    rows = []
    for word in words:
        when = last.get(word, "")[:16].replace("T", " ").replace("-", "/")
        time = escape(when) or '<span class="pending">待首次抓取</span>'
        kw = escape(word)
        item = escape(json.dumps([word], ensure_ascii=False))
        rows.append(
            f'<tr><td><input type="checkbox" value="{kw}" aria-label="選取 {kw}"></td>'
            f'<td>{kw}</td><td>{time}</td><td><button name="selected" value="{item}" aria-label="{label} {kw}">'
            f'{icon(glyph,15)}{label}</button></td></tr>'
        )
    empty = "沒有已暫停的關鍵字" if paused else "尚無監控中的關鍵字，可在上方貼上清單。"
    return (
        f'<form id="words-{state}" class="word-list" action="/clients" method="post" {"" if visible else "hidden"}>'
        f'{_fields(client, action)}'
        f'<div class="selection" hidden><span></span><button name="selected" class="bulk">{label}所選</button></div>'
        '<table><thead><tr><th><input type="checkbox" aria-label="全選符合搜尋的關鍵字"></th>'
        '<th>關鍵字</th><th>最近抓取</th><th>操作</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
        f'<p class="list-note" {"hidden" if rows else ""}>{empty}</p>'
        '<div class="pagination" hidden><span></span><button type="button">上一頁</button>'
        '<button type="button">下一頁</button></div></form>'
    )


def clients_view(cfg: Config, store: Store, path: str, q: dict, form: dict | None = None) -> str | None:
    form = form or {}
    if path == "/clients/new":
        return _editor(None, form)
    if not cfg.clients and path == "/clients" and not q.get("client"):
        return ('<h1>客戶與關鍵字</h1><section class="card first-client">'
                f'{icon("clients",32)}<h2>建立第一位客戶</h2><p>建立客戶時就可以一次貼上多組關鍵字。</p>'
                f'<a class="btn primary" href="/clients/new">{icon("plus",17)}新增客戶</a></section>')
    client = cfg.find(q.get("client")) if q.get("client") or path == "/clients/edit" else cfg.clients[0]
    if not client:
        return None
    if path == "/clients/edit":
        return _editor(client, form)
    cid = client["id"]
    words = active_keywords(client)
    active = set(words)
    paused = list(dict.fromkeys(k.strip() for k in client.get("paused_keywords", []) if k.strip() and k.strip() not in active))
    latest = dict(store.conn.execute(
        "SELECT keyword, MAX(fetched_at) FROM runs WHERE client_id=? GROUP BY keyword", (cid,)
    ))
    pending = len(active.difference(latest))
    subtitle = f"客戶代號 {escape(cid)}"
    if pending:
        subtitle += f"　·　{pending} 個待首次抓取"
    is_paused = q.get("view") == "paused"
    tabs = ""
    for key, label, count in (("active", "監控中", len(words)), ("paused", "已暫停", len(paused))):
        selected = ' aria-current="page"' if is_paused == (key == "paused") else ""
        tabs += (f'<a href="{_link(cid, view=key)}" data-view="{key}"{selected}>{label}<b>{count}</b></a>')
    return (
        '<div class="page-heading"><div><h1>客戶與關鍵字</h1>'
        '<p>按客戶管理監控清單。儲存後會在下次抓取時生效。</p></div>'
        f'<a class="btn primary" href="/clients/new">{icon("plus",17)}新增客戶</a></div>'
        f'<div class="client-layout">{_directory(cfg.clients, cid)}<section class="card workspace">'
        f'<header class="identity"><span class="client-mark">{icon("clients",22)}</span>'
        f'<div><h2>{escape(client["name"])}</h2><p>{subtitle}</p></div>'
        f'<a class="btn" href="{_link(cid,"/clients/edit")}">{icon("edit",15)}編輯客戶</a></header>'
        f'<form class="word-add" method="post" action="/clients">{_fields(client,"add")}'
        f'{_input_words(form.get("keywords",""), False, _fetch_guide(cfg,cid,len(words)))}</form>'
        '<div class="list-tools"><nav aria-label="關鍵字狀態">'
        f'{tabs}</nav><label class="find">{icon("search",16)}'
        '<input type="search" id="word-filter" placeholder="搜尋關鍵字" aria-label="搜尋關鍵字"></label></div>'
        f'{_word_list(client,words,latest,False,not is_paused)}{_word_list(client,paused,latest,True,is_paused)}'
        '<footer><p>暫停後仍保留歷史排名、案件與任務，隨時可以恢復。</p></footer></section></div>'
    )
