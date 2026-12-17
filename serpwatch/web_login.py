"""工作台登入、Authenticator 綁定及後台使用者管理。"""
from html import escape
from urllib.parse import quote

from .ui import STATIC, _MARK, document, icon


def _notice(error, message, dismiss=False):
    if not (error or message):
        return ""
    role, glyph = ("alert", "alert") if error else ("status", "check")
    close = f'<button class="tool" aria-label="關閉提示">{icon("close", 16)}</button>' if dismiss else ""
    return (f'<div class="flash" role="{role}">{icon(glyph)}'
            f'<p>{escape(error or message)}</p>{close}</div>')


def _password(field, label, new=False):
    props = 'autocomplete="new-password" minlength="10" placeholder="至少 10 個字元"' if new else 'autocomplete="current-password"'
    return (
        f'<div class="auth-field"><div><label for="auth-{field}">{label}</label>'
        f'<button type="button" hidden class="auth-show" aria-controls="auth-{field}">顯示密碼</button></div>'
        f'<input type="password" name="{field}" id="auth-{field}" {props} maxlength="256" required></div>'
    )


def _setup(secret, qr):
    # QR 圖片由本機產生。只有首次綁定時會收到設定金鑰。
    image = f'<div class="auth-qr">{qr}</div>' if qr else ""
    return (
        f'{image}<details class="auth-key"{"" if qr else " open"}>'
        '<summary>手動輸入設定金鑰</summary>'
        '<p>在 Authenticator 選擇「輸入設定金鑰」，類型選「以時間為準」。請勿分享此金鑰。</p>'
        f'<code dir="ltr">{escape(secret)}</code></details>'
    )


def login(stage="password", error="", username="", secret="", qr="", csrf="", next_url="/", message="") -> bytes:
    """獨立頁面，不載入已登入工作台的側欄、說明或客戶資料。"""
    if stage == "password":
        title = "登入工作台"
        intro = "輸入帳號與密碼，再使用 Authenticator 驗證身分。"
        form = (
            '<form method="post" action="/login">'
            f'<input type="hidden" name="next" value="{escape(next_url)}">'
            '<div class="auth-field"><label for="auth-username">帳號</label>'
            f'<input name="username" id="auth-username" value="{escape(username)}" maxlength="40" '
            'autocomplete="username" autocapitalize="none" spellcheck="false" required autofocus></div>'
            f'{_password("password", "密碼")}'
            f'<button class="primary">下一步{icon("chevron", 17)}</button></form>'
        )
    else:
        setup = stage == "setup"
        title = "綁定 Authenticator" if setup else "兩步驟驗證"
        if setup:
            instruction = ("在手機上開啟 Authenticator，按「＋」掃描下方 QR Code。"
                           if qr else "在手機上開啟 Authenticator，按「＋」加入下方金鑰。")
        else:
            instruction = "請輸入 Authenticator 中此帳號的 6 位數驗證碼。"
        intro = f'<bdi>{escape(username)}</bdi> · {instruction}'
        label = "完成綁定並登入" if setup else "驗證並登入"
        form = (
            f'{_setup(secret, qr) if setup else ""}'
            '<form method="post" action="/login/verify">'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            '<div class="auth-field"><label for="auth-code">6 位數驗證碼</label>'
            '<input name="code" id="auth-code" inputmode="numeric" autocomplete="one-time-code" '
            'pattern="[0-9]{6}" maxlength="6" title="請輸入 6 位數字" placeholder="000000" '
            f'required{"" if setup else " autofocus"}></div>'
            f'<button class="primary">{label}{icon("chevron", 17)}</button></form>'
            f'<a class="auth-back" href="/login">{icon("arrow-left", 15)}返回登入</a>'
        )
    style = (STATIC / "base.css").read_text(encoding="utf-8") + (STATIC / "login.css").read_text(encoding="utf-8")
    script = (STATIC / "login.js").read_text(encoding="utf-8")
    return (
        '<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        f'<title>{title} · SerpWatch</title><link rel="icon" href="data:image/svg+xml,{quote(_MARK)}">'
        '<script>try{document.documentElement.dataset.theme=localStorage.getItem("sw-theme")||'
        '(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light")}catch{}</script>'
        f'<style>{style}</style></head><body class="auth-page"><main class="auth-panel">'
        f'<div class="auth-brand">{_MARK}SerpWatch</div><h1>{title}</h1>'
        f'<p class="auth-intro">{intro}</p>{_notice(error, message)}{form}</main>'
        f'<script>{script}</script></body></html>'
    ).encode()


def _fields(csrf, action):
    return (f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            f'<input type="hidden" name="action" value="{action}">')


def _operator_row(account, csrf):
    name = escape(account["username"])

    def control(action, label, warning=""):
        confirm = (f' data-sw-confirm="{warning}" data-sw-ok="{label}" data-sw-danger' if warning else "")
        return (f'<form method="post" action="/users">{_fields(csrf, action)}'
                f'<input type="hidden" name="user_id" value="{int(account["id"])}">'
                f'<button{confirm}>{label}</button></form>')

    if account["enabled"]:
        state = '<span class="st closed">啟用中</span>'
        toggle = control("disable", "停用", f"停用「{name}」後，此帳號將無法繼續使用工作台。")
    else:
        state = '<span class="st">已停用</span>'
        toggle = control("enable", "啟用")
    if account["enrolled"]:
        binding = '<span class="chip positive">已綁定</span>'
        reset = control("reset_mfa", "重設驗證器", f"確定已核對「{name}」的身分？此帳號下次登入時需重新綁定 Authenticator。")
    else:
        binding = '<span class="chip">待綁定</span>'
        reset = ""
    return (f'<li><div class="auth-person"><strong>{name}</strong>{state}</div>'
            f'<span class="auth-binding">Authenticator {binding}</span>'
            f'<div class="auth-controls">{reset}{toggle}</div></li>')


def _operators(users, csrf):
    operators = [a for a in users if a["role"] == "operator"]
    rows = "".join(_operator_row(a, csrf) for a in operators)
    listing = f'<ul class="auth-list">{rows}</ul>' if rows else '<p class="empty">尚未建立營運帳號。</p>'
    return (
        '<div><section class="card"><h2>新增營運帳號</h2>'
        '<p class="muted">營運人員可使用所有業務功能，首次登入時需自行綁定 Authenticator。</p>'
        f'<form class="auth-create" method="post" action="/users">{_fields(csrf, "create")}'
        '<div class="auth-field"><label for="auth-username">帳號</label>'
        '<input name="username" id="auth-username" autocomplete="off" autocapitalize="none" '
        'spellcheck="false" minlength="3" maxlength="40" aria-describedby="auth-format" required></div>'
        f'{_password("password", "初始密碼", True)}'
        f'<button class="primary">{icon("plus", 16)}建立帳號</button></form>'
        '<p class="muted" id="auth-format">帳號限 3–40 個字元，以英文字母或數字開頭，可加底線、句點及連字號。英文字母不分大小寫。</p>'
        '</section><section class="card"><h2>營運帳號'
        f'<span class="chip">{len(operators)}</span></h2>{listing}</section></div>'
    )


def manage(user, users, csrf, error="", message="") -> bytes:
    admin = user["role"] == "admin"
    title = "工作台帳號" if admin else "帳號安全"
    role = "超級管理員" if admin else "營運人員"
    body = (
        f'<header class="page-heading"><div><h1>{title}</h1></div></header>'
        f'{_notice(error, message, dismiss=True)}<div class="auth-settings{" auth-admin" if admin else ""}">'
        f'{_operators(users, csrf) if admin else ""}'
        f'<section class="card auth-personal"><h2>{icon("account")} 我的帳號</h2>'
        f'<div class="auth-person"><strong>{escape(user["username"])}</strong><span class="chip owned">{role}</span></div>'
        f'<p class="auth-enrolled">{icon("done", 16)}Authenticator 已綁定</p>'
        f'<form method="post" action="/users">{_fields(csrf, "password")}<h2>變更密碼</h2>'
        f'{_password("current_password", "目前密碼")}{_password("new_password", "新密碼", True)}'
        '<p class="muted">變更後，此帳號會在所有裝置上登出。</p>'
        '<button>更新密碼</button></form></section></div>'
    )
    return document(title, body, active="users", css=(STATIC / "login.css").read_text(encoding="utf-8"),
                    js=(STATIC / "login.js").read_text(encoding="utf-8")).encode()
