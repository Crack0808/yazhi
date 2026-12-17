"""工作台和可離線開啟的報告共用的頁首、圖示與樣式。"""
from contextvars import ContextVar
from html import escape
from pathlib import Path
from urllib.parse import quote

STATIC = Path(__file__).with_name("static")
current_user = ContextVar("current_user", default=None)

# 24 × 24 線框圖示，不依賴網路或第三方字型。
_PATHS = {
    "account": "M15 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M4 21v-2c0-6 14-6 14 0v2 M17 12l2 2 4-5",
    "case": "M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z M3 10h18",
    "layers": "m2 7 10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5",
    "file": "M5 4a2 2 0 0 1 2-2h7l5 5v13a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2Z M14 2v6h5 M9 12h6 M9 16h5",
    "chart": "M4 3v16a1 1 0 0 0 1 1h16 M9 15v-4 M14 15V5 M19 15V8",
    "target": "M21 12a9 9 0 1 1-9-9 M16.5 12a4.5 4.5 0 1 1-4.5-4.5 M12 12l5-5V4l3-3v3h3l-3 3h-3",
    "list": "M9 5h12 M9 12h12 M9 19h12 M3 5h1 M3 12h1 M3 19h1",
    "plus": "M5 12h14 M12 5v14",
    "send": "m21 3-7 18-4-8-8-4z M10 13 21 3",
    "edit": "m15 5 4 4 M4 20l4.7-1L21 6.7a2 2 0 0 0 0-2.8l-1-1a2 2 0 0 0-2.8 0L5 15.2z",
    "pause": "M8 5v14 M16 5v14",
    "play": "M6 4v16l13-8Z",
    "chevron": "m9 6 6 6-6 6",
    "down": "m6 9 6 6 6-6",
    "up-right": "M6 18 18 6 M6 6h12v12",
    "link": "M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7 M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7",
    "check": "m5 12 5 5 10-11",
    "done": "M21 12a9 9 0 1 1-4-7.5 M8 11l4 4 9-10",
    "arrow-left": "M20 12H4 M11 5l-7 7 7 7",
    "flag": "M5 22V4c6-5 9 4 15 0v11c-6 4-9-5-15 0",
    "search": "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Z M16 16l5 5",
    "clock": "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 0 1 19 0Z M12 6v6l4 2",
    "alert": "M10.2 4a2 2 0 0 1 3.6 0l8 14a2 2 0 0 1-1.8 3H4a2 2 0 0 1-1.8-3z M12 9v4 M12 17v.1",
    "sun": "M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0 M12 1v2 M12 21v2 M1 12h2 M21 12h2 M4 4l1.5 1.5 M18.5 18.5 20 20 M4 20l1.5-1.5 M18.5 5.5 20 4",
    "moon": "M20.8 14.7a9.4 9.4 0 1 1-11.6-11.6 8.2 8.2 0 0 0 11.6 11.6Z",
    "refresh": "M21 4v6h-6 M3 20v-6h6 M4 9a8.5 8.5 0 0 1 14-3l3 4 M20 15a8.5 8.5 0 0 1-14 3l-3-4",
    "clients": "M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M5 21v-2c0-6 14-6 14 0v2 M19 5a3.5 3.5 0 0 1 0 6 M5 5a3.5 3.5 0 0 0 0 6 M2 19v-1q0-2 2-3 M22 19v-1q0-2-2-3",
    "sort": "M8 20V4L4 8 M16 4v16l4-4",
    "news": "M5 20h14q2 0 2-2V8h-4 M5 20q-2 0-2-2V4h14v14q0 2 2 2 M7 8h6 M7 12h6 M7 16h3",
    "chat": "M5 4h14q2 0 2 2v9q0 2-2 2h-8l-6 4v-4q-2 0-2-2V6q0-2 2-2 M8 9h8 M8 13h5",
    "globe": "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 0 1 19 0 M2.5 12h19 M12 2.5c-5 4-5 15 0 19 5-4 5-15 0-19",
    "filter": "M3 6h3 M10 6h11 M3 17h11 M18 17h3 M10 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0 M18 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
    "help": "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 0 1 19 0 M9 9a3 3 0 1 1 5 2c-1 1-2 1-2 3 M12 17h.01",
    "close": "m6 6 12 12 M6 18 18 6",
    "branch": "M4 8h6q3 0 3 3v5q0 2 2 2h5 M17 15l3 3-3 3 M10 8q3 0 3-2h7 M17 3l3 3-3 3",
    "inbox": "M2 13 6 4h12l4 9v5q0 2-2 2H4q-2 0-2-2z M2 13h6l1.5 3h5l1.5-3h6",
    "menu": "M4 6h16 M4 12h16 M4 18h16",
    "logout": "M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h5 M10 12h11 M16 7l5 5-5 5",
}


def icon(name: str, size: int = 18) -> str:
    return (f'<svg class="ico" aria-hidden="true" width="{size}" height="{size}" viewBox="0 0 24 24" '
            f'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
            f'stroke-linejoin="round"><path d="{_PATHS[name]}"/></svg>')


_MARK = ('<svg xmlns="http://www.w3.org/2000/svg" width="36" height="36" viewBox="0 0 36 36" fill="none" aria-hidden="true">'
         '<rect width="36" height="36" rx="10" fill="#4F5BD5"/>'
         '<path d="M7 22L17.5 11H26L15.5 22Z" fill="#B7BEFF"/>'
         '<path d="M9 26L19.5 15H28L17.5 26Z" fill="white"/>'
         '<path d="M19 10H28V19" stroke="white" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/></svg>')

# 側邊欄依工作流程分組：先看案件與報告，再執行壓制，最後是基礎設定。
_NAV = (
    ("總覽", (("cases", "/", "case", "案件管理"),
              ("reports", "/reports/index.html", "chart", "監控報告"))),
    ("壓制執行", (("plan", "/plan", "layers", "壓制規劃"),
                ("hosts", "/plan/hosts", "search", "找宿主"),
                ("accounts", "/accounts", "account", "媒體帳號"),
                ("domains", "/domains", "globe", "網域與收錄"))),
    ("基礎設定", (("clients", "/clients", "clients", "客戶與關鍵字"),)),
)

_HELP = (
    '<div class="popup"><strong>工作台使用說明</strong><p>在「客戶與關鍵字」新增客戶，貼上要監控的關鍵字。</p>'
    '<p>在「媒體帳號」登入，再到「壓制規劃」選擇帳號、編輯文章與查看發布效果。</p>'
    '<p>到「網域與收錄」追蹤網域，連結 WordPress 後發布長短文、檢查收錄與排名。</p>'
    '<p>在終端機執行 <code>python3 -m serpwatch fetch</code> 抓取最新排名。</p>'
    '<p>「從監控同步」使用已儲存的結果更新案件，不會再次請求搜尋服務。</p>'
    '<p>點選案件標題進行分流，或從案件內關聯壓制任務。若需更新靜態報告，執行 <code>python3 -m serpwatch report</code>。</p>'
    '<p class="help-keys"><kbd>/</kbd> 聚焦搜尋框　<kbd>Esc</kbd> 關閉選單與彈出視窗</p></div>'
)


def _nav(active: str, client_id: str) -> str:
    groups = []
    for label, items in _NAV:
        links = []
        for key, href, glyph, text in items:
            attrs = ""
            if key == "reports" and active == "reports":
                href = "index.html"
            if client_id and key in ("accounts", "plan", "hosts", "clients", "domains"):
                href += "?client=" + quote(client_id, safe="")
            if key == active:
                attrs += ' aria-current="page"'
            tail = ""
            if key == "reports" and active != "reports":
                attrs += ' target="_blank" rel="noopener"'
                tail = f'<i class="ext" title="在新分頁開啟">{icon("up-right", 13)}</i>'
            cls = ' class="sub"' if key == "hosts" else ""
            links.append(f'<a href="{href}"{cls}{attrs} data-nav-tip="{text}">{icon(glyph, 18)}<span>{text}</span>{tail}</a>')
        groups.append(f'<div class="nav-group"><p class="nav-label">{label}</p>{"".join(links)}</div>')
    return "".join(groups)


def _login_nav(active: str) -> str:
    # 離線報告可能在登入者提交表單時產生，不在報告中寫入帳號或工作階段資料。
    user = current_user.get()
    if not user or active == "reports":
        return ""
    label = "工作台帳號" if user["role"] == "admin" else "帳號安全"
    selected = ' aria-current="page"' if active == "users" else ""
    return (
        '<div class="login-nav">'
        f'<a href="/users"{selected} title="{label}">{icon("account", 18)}<span>{label}<small>{escape(user["username"])}</small></span></a>'
        '<form action="/logout" method="post">'
        f'<button class="tool" name="csrf" value="{escape(user["csrf"])}" title="登出" aria-label="登出">'
        f'{icon("logout", 16)}<span>登出</span></button></form></div>'
    )


def document(title: str, body: str, active: str = "cases", css: str = "", js: str = "", client_id: str = "") -> str:
    """把 CSS 和 JS 一併內嵌，保留靜態報告的可攜性。"""
    style = (STATIC / "base.css").read_text(encoding="utf-8")
    script = (STATIC / "base.js").read_text(encoding="utf-8")
    wordmark = f'<a class="wordmark" href="/">{_MARK}<span><b>SerpWatch</b><small>搜尋結果監控與壓制</small></span></a>'
    return (
        '<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        f'<title>{escape(title)} · SerpWatch</title>'
        f'<link rel="icon" href="data:image/svg+xml,{quote(_MARK)}">'
        '<script>document.documentElement.classList.add("js");'
        'try{const t=localStorage.getItem("sw-theme")||(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");'
        'document.documentElement.dataset.theme=t}catch{}</script>'
        f'<style>{style}{css}</style></head><body class="view-{active}">'
        '<a class="skip" href="#content">跳到主要內容</a>'
        '<aside class="sidebar sitebar" id="sidebar" aria-label="工作台選單">'
        f'<div class="side-head">{wordmark}'
        f'<button type="button" class="tool side-close" aria-label="關閉選單">{icon("close", 18)}</button></div>'
        f'<nav class="sections" aria-label="主要選單">{_nav(active, client_id)}</nav>'
        f'{_login_nav(active)}'
        '<div class="side-foot tools">'
        '<span class="local-label"><i></i><span>本機工作台</span></span>'
        f'<button type="button" class="tool theme" aria-label="切換顯示模式">{icon("moon", 18)}{icon("sun", 18)}</button>'
        f'<details class="help pop"><summary class="tool" aria-label="操作說明" title="操作說明">{icon("help", 18)}</summary>'
        f'{_HELP}</details></div></aside>'
        '<div class="scrim" hidden></div>'
        '<div class="main-col">'
        '<header class="topbar">'
        f'<button type="button" class="tool menu" aria-label="開啟選單" aria-controls="sidebar" aria-expanded="false">{icon("menu", 20)}</button>'
        f'{wordmark}</header>'
        f'<main class="frame" id="content">{body}</main></div><script>{script}\n{js}</script></body></html>'
    )
