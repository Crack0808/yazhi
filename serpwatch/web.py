"""本機處置工作台：python3 -m serpwatch serve，只綁定 127.0.0.1。"""
from __future__ import annotations

import json
import mimetypes
import secrets
import sqlite3
import time
import urllib.parse
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, RLock, Thread
from typing import Any, Dict, List, Optional

from .cases import STATUSES, check_url
from .client_settings import save_client
from .config import Config, ConfigChangedError
from .login import WorkbenchAuth
from .login_http import LoginGate
from .drafts import render
from .plan import TASK_STATUSES, Planner
from .publishing import Publisher, publication
from .publish_settings import has_channel
from . import web_accounts, web_publish
from .accounts import Accounts
from .domain_content import Content
from .provision import Provision
from .host_actions import HostActions, PATH as HOSTS, TABS as HOST_TABS
from .direct import Direct, CALLBACK
from .report import generate_reports
from .web_plan import plan_page, plan_post, plan_url
from .ui import STATIC, document, icon
from .web_cases import case_index, status_chip
from .web_clients import clients_view
from .routes import QUESTIONS, ROUTES, recommend
from .store import Store

TEXT_FIELDS = [
    ("details", "問題內容說明", "逐句引用有問題的原文，或說明哪裡不實、過時、侵權"),
    ("evidence", "佐證資料", "證明文件、原作品網址、判決書、和解紀錄等"),
    ("contact", "對方聯絡方式", "媒體編輯部信箱、作者聯絡方式等"),
    ("removed_words", "已從網頁移除的字詞", "只在「網頁已修改」時填，用於 Google 移除過時內容"),
    ("person", "當事人姓名", "只在涉及個人資料時填"),
]
FORM_PATHS = ("/clients", HOSTS, "/accounts", "/domains", web_publish.EDITOR, web_publish.SETTINGS)
MAX_FEEDBACK_BYTES = 16 * 1024**2


def _valid_id(value: str) -> bool:
    return len(value) <= 19 and value.isdecimal() and 0 < int(value) < 2**63


def _page(title: str, body: str, flash: str = "", active: str = "cases", client_id: str = "") -> bytes:
    notice = (
        f'<div class="flash" role="status">{icon("check", 18)}{escape(flash)}'
        f'<button class="tool" aria-label="關閉提示">{icon("close", 16)}</button></div>'
    ) if flash else ""
    css, js = "", ""
    if active in ("cases", "clients"):
        css = (STATIC / f"{active}.css").read_text(encoding="utf-8")
        js = (STATIC / f"{active}.js").read_text(encoding="utf-8")
    elif active == "detail":
        active = "cases"
        css = (STATIC / "detail.css").read_text(encoding="utf-8")
        js = (STATIC / "cases.js").read_text(encoding="utf-8")
    return document(title, notice + body, active=active, css=css, js=js, client_id=client_id).encode("utf-8")


def _missing(title="找不到這個頁面", back="/", label="返回案件工作台", active="cases") -> bytes:
    body = (
        '<section class="card"><p class="muted">404</p>'
        f'<h1>{escape(title)}</h1>'
        '<p class="empty">網址可能有誤，或資料已移除。請確認網址，或返回清單重新選擇。</p>'
        f'<a class="btn primary" href="{back}">{icon("arrow-left", 16)}{label}</a></section>'
    )
    return document("404 · " + title, body, active=active).encode()


def _form_route(cfg, path, form):
    """只帶回已知的頁面定位欄位，不把表單內容、憑證或錯誤訊息放進網址。"""
    from . import host_tavily, web_domains

    params = {}
    action = form.get("action")
    if path == "/clients":
        path = {"create": "/clients/new", "edit": "/clients/edit"}.get(action, path)
    if path != "/clients/new" and cfg.find(form.get("client")):
        params["client"] = form["client"]

    def add_id(field, name=None):
        value = form.get(field, "")
        if _valid_id(value):
            params[name or field] = value

    if path == HOSTS:
        if form.get("tab") in HOST_TABS:
            params["tab"] = form["tab"]
        if form.get("topic") in host_tavily.TOPICS:
            params["topic"] = form["topic"]
    elif path == "/domains":
        if form.get("tab") in web_domains.TABS:
            params["tab"] = form["tab"]
        if params.get("tab") == "articles":
            add_id("article")
            if "article" not in params and action in ("save", "publish"):
                params["new"] = "1"
    elif path == "/accounts":
        add_id("task")
        if action == "create":
            params["new"] = "1"
        if action in ("create", "configure_app") and form.get("platform") in web_accounts.PLATFORMS:
            params["apps" if action == "configure_app" else "platform"] = form["platform"]
        if action in ("edit", "compose", "confirm"):
            add_id("account_id", {"edit": "edit", "compose": "write", "confirm": "login"}[action])
    elif path in (web_publish.EDITOR, web_publish.SETTINGS):
        add_id("task")
        add_id("case_id")
    return path, params


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.store = Store(cfg.resolve(cfg.settings["db"]))
        self.planner = Planner(self.store, cfg)
        self.cases = self.planner.cases
        self.lock = RLock()
        self.publisher = Publisher(self)
        self.direct = Direct(self)
        self.accounts = Accounts(self)
        self.content = Content(self)
        self.provision = Provision(self)
        self.hosts = HostActions(self)

    def refresh_config(self) -> None:
        """工作台可能持續開著，讀取期間在外部修改的標記與監控清單。"""
        if not self.cfg.changed_on_disk():
            return
        try:
            cfg = Config(self.cfg.path)
        except (SystemExit, ValueError) as e:
            raise ConfigChangedError(f"無法讀取最新設定，請檢查設定檔。{e}") from e
        if cfg.resolve(cfg.settings["db"]) != self.cfg.resolve(self.cfg.settings["db"]):
            raise ConfigChangedError("資料庫路徑已改變，請重新啟動工作台。")
        self.cfg = self.planner.cfg = cfg

    def client(self, cid: str) -> Dict[str, Any]:
        for c in self.cfg.clients:
            if c["id"] == cid:
                return c
        return {"id": cid, "name": cid}

    # ---------------------------------------------------------------- 頁面
    def clients_page(self, path: str, q: dict, form: Optional[dict] = None, error: str = "") -> Optional[bytes]:
        body = clients_view(self.cfg, self.store, path, q, form)
        if body is None:
            return None
        if error:
            body = f'<p class="client-error" role="alert">{icon("alert", 18)}{escape(error)}</p>' + body
        title = {"/clients/new": "新增客戶", "/clients/edit": "編輯客戶"}.get(path, "客戶與關鍵字")
        return _page(title, body, q.get("msg", ""), active="clients",
                     client_id=q.get("client") if self.cfg.find(q.get("client")) else "")

    def update_client(self, form: dict) -> str:
        requested = form.get("new_id", "").strip()
        if form.get("action") == "create" and requested:
            if has_channel(self.cfg, requested):
                raise ValueError("此代號已有發布設定，請更換或留空自動產生。")
            # 移出設定的舊客戶可能仍有歷史資料，避免重用代號造成誤連。
            for table in ("runs", "cases", "plan_tasks", "media_accounts", "domain_jobs", "domain_watch",
                          "content_sites", "content_articles", "provision_hosts", "provision_jobs"):
                if self.store.conn.execute(
                    f"SELECT 1 FROM {table} WHERE client_id=? COLLATE NOCASE LIMIT 1", (requested,)
                ).fetchone():
                    raise ValueError("這個代號已有歷史資料，請更換或留空自動產生。")
        cid, msg = save_client(self.cfg, form)
        try:
            # 只重算此客戶的案件，所有資料都來自本機快照。
            self.cases.sync(self.store, self.cfg, cid)
            generate_reports(self.cfg, self.store, cid)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise ConfigChangedError(f"已儲存客戶設定，但本機案件或報告未更新。請重新同步並產生報告。{exc}") from exc
        params = {"client": cid, "msg": msg}
        if form.get("action") == "resume":
            params["view"] = "paused"
        return "/clients?" + urllib.parse.urlencode(params)

    def list_page(self, q: Dict[str, str]) -> bytes:
        body = case_index(self.store, self.cfg, self.cases, q)
        return _page("案件工作台", body, q.get("msg", ""))

    def _case_tasks(self, case: Dict[str, Any], url: str) -> str:
        case_id = case["id"]
        rows = []
        for task in self.planner.tasks_for_case(case_id):
            rows.append(
                f'<form method="post" action="/case/{case_id}/task" class="linked-task">'
                f'<input type="hidden" name="task_id" value="{task["id"]}">'
                f'<span class="st">{escape(TASK_STATUSES[task["status"]])}</span>'
                f'<a href="{url}#task-{task["id"]}">#{task["id"]} {escape(task["title"])}</a>'
                '<button name="action" value="unlink">解除關聯</button></form>'
            )
        empty = '<p class="muted">尚未關聯任務。可選擇既有任務，或從壓制規劃建立新任務。</p>'
        return (
            f'<section class="card" id="tasks"><h2>{icon("layers", 20)}壓制任務</h2>'
            + ("".join(rows) or empty)
            + f'<div class="row"><a class="btn" href="{url}#tasks">關聯既有任務</a>'
            f'<a class="btn" href="{url}">從壓制規劃建立任務 →</a></div></section>'
        )

    def case_page(self, case_id: int, q: Dict[str, str]) -> Optional[bytes]:
        c = self.cases.get(case_id)
        if not c:
            return None
        client = self.client(c["client_id"])
        planning = escape(plan_url(c["client_id"], case_id))
        t = c["triage"]
        recs = recommend(t)
        drafts = self.cases.drafts(case_id)

        # 分流表單
        fs = []
        for field, question, options in QUESTIONS:
            opts = "".join(
                f"<label><input type=\"radio\" name=\"{field}\" value=\"{v}\"{' checked' if t.get(field) == v else ''}>{escape(text)}</label>"
                for v, text in options
            )
            fs.append(f"<fieldset><legend>{escape(question)}</legend><div class=\"opts\">{opts}</div></fieldset>")
        for field, label, hint in TEXT_FIELDS:
            fs.append(
                f"<label class=\"block\" for=\"f_{field}\">{escape(label)} <small>{escape(hint)}</small></label>"
                f"<textarea id=\"f_{field}\" name=\"{field}\" rows=\"3\">{escape(t.get(field, ''))}</textarea>"
            )
        triage = (
            f"<form method=\"post\" action=\"/case/{case_id}/triage\">{''.join(fs)}"
            "<div class=\"row\"><button class=\"primary\">儲存分流並更新建議</button></div></form>"
        )
        # 已分流的案件預設收合成摘要，讓處置路線不必捲過整份問卷。
        answers = {field: dict(options).get(t.get(field, "")) for field, _, options in QUESTIONS}
        flags = [answers.get("page_state"), answers.get("source_type"),
                 {"yes": "可舉證不實", "partial": "不實有爭議"}.get(t.get("false_claims", "")),
                 "揭露個資" if t.get("personal_info") == "yes" else None,
                 "侵權轉載" if t.get("copyright") == "yes" else None,
                 "違反平台規則" if t.get("platform_violation") == "yes" else None,
                 "內容已過時" if t.get("outdated") == "yes" else None]
        if any(answers.values()):
            done = sum(1 for value in answers.values() if value)
            chips = "".join(f'<span class="chip">{escape(flag)}</span>' for flag in flags if flag)
            triage = (
                f'<details class="triage-fold"><summary><span class="triage-sum"><b>已回答 {done}/{len(QUESTIONS)} 題</b>'
                f'{chips}</span><span class="triage-edit">{icon("edit", 15)}<span>修改分流</span><span>收合</span></span></summary>'
                f'{triage}</details>'
            )

        # 路線卡片
        def route_card(rid: str, why: str) -> str:
            r = ROUTES[rid]
            body = drafts[rid]["body"] if rid in drafts else render(rid, c, client, self.cfg.settings)
            saved = f"草稿已儲存（{drafts[rid]['updated_at'][:16].replace('T', ' ')}）" if rid in drafts else "自動產生，尚未儲存"
            confirm = (' data-sw-confirm="重新產生會以分流資料覆蓋已儲存的草稿，目前的修改將無法復原。" '
                       'data-sw-ok="覆蓋並重新產生" data-sw-danger') if rid in drafts else ""
            needs = "".join(f"<li>{escape(n)}</li>" for n in r["needs"])
            link = f"<a href=\"{escape(r['link'])}\" target=\"_blank\" rel=\"noopener\">官方入口 ↗</a>" if r["link"] else ""
            if rid == "suppress":
                link = f'<a href="{planning}">打開壓制規劃 →</a>'
            return (
                f"<div class=\"route\" id=\"r_{rid}\"><h4>{escape(r['name'])}</h4>"
                + (f"<div class=\"why\">{escape(why)}</div>" if why else "")
                + f"<dl><dt>預估時間</dt><dd>{escape(r['eta'])}</dd><dt>成功機會</dt><dd>{escape(r['odds'])}</dd>"
                f"<dt>需要準備</dt><dd><ul style=\"margin:0;padding-left:18px\">{needs}</ul></dd></dl>"
                f"<div class=\"note\">{escape(r['note'])}</div>"
                f"<form method=\"post\" action=\"/case/{case_id}/draft\"><input type=\"hidden\" name=\"route\" value=\"{rid}\">"
                f"<textarea class=\"draft\" id=\"d_{rid}\" aria-label=\"{escape(r['name'])}草稿\" name=\"body\">{escape(body)}</textarea>"
                f"<div class=\"row\"><button class=\"primary\" name=\"action\" value=\"save\">儲存草稿</button>"
                f"<button name=\"action\" value=\"reset\"{confirm}>依分流資料重新產生</button>"
                f"<button type=\"button\" data-copy=\"d_{rid}\">複製</button>{link}"
                f"<span class=\"muted\">{saved}</span></div></form></div>"
            )

        rec_ids = [r for r, _ in recs]
        if recs:
            routes_html = "".join(route_card(rid, why) for rid, why in recs)
        else:
            routes_html = "<p class=\"empty\">先完成分流問題，這裡會列出建議的處置路線。</p>"
        others = [rid for rid in ROUTES if rid not in rec_ids]
        more = (
            "<details class=\"more\"><summary>其他路線（手動選用）</summary>"
            + "".join(route_card(rid, "") for rid in others) + "</details>"
        ) if others else ""

        # 狀態與紀錄
        status_opts = "".join(
            f"<option value=\"{k}\"{' selected' if c['status'] == k else ''}>{escape(v)}</option>" for k, v in STATUSES.items()
        )
        status_form = (
            f"<form method=\"post\" action=\"/case/{case_id}/status\">"
            f"<label class=\"block\" for=\"st\">狀態</label><select id=\"st\" name=\"status\">{status_opts}</select>"
            "<label class=\"block\" for=\"stn\">說明 <small>例如申請編號、送出管道、對方回覆</small></label>"
            "<textarea id=\"stn\" name=\"note\" rows=\"2\"></textarea>"
            "<div class=\"row\"><button class=\"primary\">更新狀態</button></div></form>"
        )
        note_form = (
            f"<form method=\"post\" action=\"/case/{case_id}/note\">"
            "<label class=\"block\" for=\"nt\">新增紀錄</label><textarea id=\"nt\" name=\"note\" rows=\"2\"></textarea>"
            "<div class=\"row\"><button>新增</button></div></form>"
        )
        events = "".join(
            f"<li><time>{escape(e['at'][:16].replace('T', ' '))}</time>{escape(e['text'])}</li>"
            for e in self.cases.events(case_id)
        )
        if not c["in_serp"] and not c["keywords"]:
            rank = "已停止監控相關關鍵字"
        elif not c["in_serp"]:
            rank = f"<span class=\"gone\">已不在任何關鍵字的前 {self.cfg.depth} 名，也不在特殊區塊</span>"
        else:
            where = [f"自然排名第 {c['latest_rank']} 名"] if c["latest_rank"] else []
            where += [f"出現在{escape(b)}" for b in c["blocks"]]
            rank = "・".join(where) or "待更新監控資料"

        client_url = "/?" + urllib.parse.urlencode({"client": c["client_id"]})
        head = (
            f'<a class="case-back" href="{escape(client_url)}">{icon("arrow-left", 16)}{escape(client["name"])} 的案件</a>'
            f'<div class="case-head"><div><div class="case-meta">案件 #{case_id}{status_chip(c["status"])}</div>'
            f'<h1>{escape(c["title"] or c["url"])}</h1>'
            f'<a class="url" href="{escape(c["url"])}" target="_blank" rel="noopener">{escape(c["url"])} {icon("up-right", 15)}</a>'
            f'<p class="excerpt">{escape(c["snippet"])}</p>'
            f'<p class="case-meta"><span>{rank}</span><span>最高第 {c["best_rank"] or "—"} 名</span>'
            f'<span>關鍵字　{escape("、".join(c["keywords"]) or "—")}</span></p></div>'
            f'<form method="post" action="/case/{case_id}/check" data-busy="檢查中">'
            f'<button>{icon("globe", 17)}檢查原網頁狀態</button><p class="muted">檢查結果會寫入案件紀錄</p></form></div>'
        )
        body = (
            f'{head}<nav class="case-jumps" aria-label="案件內容"><a href="#triage">案件分流</a>'
            '<a href="#routes">處置路線</a><a href="#tasks">壓制任務</a><a href="#progress">處理進度</a></nav>'
            f'<div class="case-layout"><div><section class="card" id="triage"><h2>{icon("branch",20)}案件分流</h2>{triage}</section>'
            f'<section class="card" id="routes"><h2>{icon("flag",20)}處置路線</h2>{routes_html}{more}</section></div>'
            f'<div>{self._case_tasks(c, planning)}<section class="card" id="progress">'
            f'<h2>{icon("clock",20)}處理進度</h2>{status_form}{note_form}<h3>案件紀錄</h3>'
            f'<ol class="timeline">{events}</ol></section></div></div>'
        )
        return _page(c["title"], body, q.get("msg", ""), active="detail")

    # ---------------------------------------------------------------- 動作
    def post(self, path: str, form: Dict[str, str]) -> Optional[str]:
        if path == HOSTS:
            return self.hosts.post(form)
        if path == "/domains":
            if form.get("action","").startswith("vps_"):
                return self.provision.post(form)
            return self.content.post(form)
        if path == "/accounts":
            return self.accounts.post(form)
        if path in (web_publish.EDITOR, web_publish.SETTINGS):
            return web_publish.post(self.publisher, path, form)
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "case" and parts[2] == "check":
            if not _valid_id(parts[1]):
                return None
            return self._check_case(int(parts[1]))
        with self.lock:
            return self._post_local(path, form)

    def _check_case(self, case_id: int) -> Optional[str]:
        with self.lock:
            self.refresh_config()
            case = self.cases.get(case_id)
            if not case:
                return None

        # 連外時釋放工作台鎖。其他操作仍可更新案件進度與紀錄。
        result = check_url(case["url"])
        with self.lock, self.cases.conn:
            self.cases.conn.execute("BEGIN IMMEDIATE")
            current = self.cases.get(case_id)
            if not current:
                return None
            if any(current[k] != case[k] for k in ("client_id", "key", "url")):
                raise ConfigChangedError("檢查期間案件或原網頁已變更，結果未寫入。請重新檢查。")
            self.cases.log(case_id, "check", f"原網頁檢查：{result}")
        return f"/case/{case_id}?" + urllib.parse.urlencode({"msg": result})

    def _post_local(self, path: str, form: Dict[str, str]) -> Optional[str]:
        self.refresh_config()
        if path == "/clients":
            return self.update_client(form)
        if path.startswith("/plan/"):
            return plan_post(self.planner, self.cfg.clients, path, form)
        if path == "/sync":
            s = self.cases.sync(self.store, self.cfg)
            msg = f"同步完成：新增 {s['created']}、更新 {s['updated']}、離開監控範圍 {s['left_serp']}、重新出現 {s['returned']}"
            return "/?" + urllib.parse.urlencode({"msg": msg})
        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "case" or not _valid_id(parts[1]):
            return None
        case_id, action = int(parts[1]), parts[2]
        case = self.cases.get(case_id)
        if not case:
            return None
        back = f"/case/{case_id}"
        msg = ""
        if action == "triage":
            triage = {f: form.get(f, "") for f, _, _ in QUESTIONS}
            triage.update({f: form.get(f, "").strip() for f, _, _ in TEXT_FIELDS})
            self.cases.save_triage(case_id, {k: v for k, v in triage.items() if v})
            msg = "分流已儲存，建議路線已更新"
        elif action == "draft":
            route = form.get("route", "")
            if route not in ROUTES:
                return back
            if form.get("action") == "reset":
                with self.cases.conn:
                    self.cases.conn.execute("DELETE FROM case_drafts WHERE case_id=? AND route=?", (case_id, route))
                msg = f"已重新產生「{ROUTES[route]['name']}」草稿"
            else:
                self.cases.save_draft(case_id, route, form.get("body", ""))
                msg = f"已儲存「{ROUTES[route]['name']}」草稿"
            return back + "?" + urllib.parse.urlencode({"msg": msg}) + f"#r_{route}"
        elif action == "task":
            tid = form.get("task_id", "")
            if not _valid_id(tid) or form.get("action") != "unlink":
                return None
            if not self.planner.set_case_link(case_id, int(tid), False):
                return None
            msg = "已解除關聯，任務仍保留在壓制規劃中"
            return back + "?" + urllib.parse.urlencode({"msg": msg}) + "#tasks"
        elif action == "status":
            status = form.get("status", "")
            if status in STATUSES:
                self.cases.set_status(case_id, status, form.get("note", "").strip())
                msg = "狀態已更新"
                if status == "suppress":
                    return back + "?" + urllib.parse.urlencode({"msg": msg}) + "#tasks"
        elif action == "note":
            note = form.get("note", "").strip()
            if note:
                self.cases.log(case_id, "note", note)
                msg = "已新增紀錄"
        else:
            return None
        anchor = {"triage": "#routes", "status": "#progress", "note": "#progress"}.get(action, "")
        return back + ("?" + urllib.parse.urlencode({"msg": msg}) if msg else "") + anchor


def make_handler(app: App, port: int = 0):
    # 瀏覽器會預開閒置連線。只在處理共用設定與 SQLite 連線時互斥。
    app_lock = app.lock
    feedback = {}

    class Handler(LoginGate, BaseHTTPRequestHandler):
        auth = WorkbenchAuth(app.cfg)

        def log_message(self, fmt: str, *args: Any) -> None:  # 安靜一點
            pass

        def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, to: str) -> None:
            self.send_response(303)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def _form_error(self, path, form, page, code=400):
            # POST → 303 → GET。只暫存已渲染的頁面，每個分頁各取一次，不保存原始表單。
            with app_lock:
                route, params = _form_route(app.cfg, path, form)
                params["form_error"] = secrets.token_urlsafe(24)
                location = route + "?" + urllib.parse.urlencode(params)
                now = time.monotonic()
                if len(page) > MAX_FEEDBACK_BYTES:
                    page = _page("表單內容過大", "<p>表單內容過大，請縮小後再試。</p>")
                size = len(page) + sum(len(body) for _, _, body in feedback.values())
                while feedback:
                    key = next(iter(feedback))
                    expires, _, body = feedback[key]
                    if expires > now and len(feedback) < 16 and size <= MAX_FEEDBACK_BYTES:
                        break
                    size -= len(body)
                    del feedback[key]
                feedback[(self.token, location)] = (now + 120, code, page)
            self._redirect(location)

        def _workbench_get(self) -> None:
            u = urllib.parse.urlsplit(self.path)
            if u.path == CALLBACK:
                # HTTPS 代理只需公開回呼，後續導航一律回到本機工作台。
                origin = "http://127.0.0.1:" + str(self.server.server_address[1])
                try:
                    args = urllib.parse.parse_qs(u.query, keep_blank_values=True, max_num_fields=30)
                    if any(len(v) != 1 for v in args.values()):
                        raise ValueError
                    return self._redirect(origin + app.direct.callback({k: v[0] for k, v in args.items()}))
                except (ValueError, OSError, sqlite3.Error):
                    return self._redirect(origin + "/accounts?msg=" + urllib.parse.quote("授權連結失效，請重新登入。"))
            with app_lock:
                app.direct.port = self.server.server_address[1]
                entry = feedback.pop((self.token, self.path), None)
                if not entry or entry[0] <= time.monotonic():
                    return self._get_page()
            self._send(entry[1], entry[2])

        def _get_page(self) -> None:
            u = urllib.parse.urlsplit(self.path)
            # status= 表示「全部」，只有省略 status 時才預設為「未結案」。
            q = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
            try:
                app.refresh_config()
                if u.path == "/users":
                    return self._send(200, self._users_page())
                if u.path == "/":
                    return self._send(200, app.list_page(q))
                if u.path == HOSTS:
                    from .web_hosts import render as host_page
                    try:
                        page = host_page(app, q)
                    except ValueError as exc:
                        return self._send(400, _page("找宿主", f"<p>{escape(str(exc))}</p>", active="plan"))
                    if not page:
                        return self._send(404, _missing("找不到客戶", "/clients", "返回客戶清單", "clients"))
                    return self._send(200, page)
                if u.path in ("/domains", "/domains/results", "/domains/builds", "/domains/serpwatch-site.zip"):
                    from . import web_provision
                    if u.path == "/domains/serpwatch-site.zip":
                        return self._send(200, web_provision.kit(), "application/zip")
                    if u.path == "/domains/builds":
                        if not app.cfg.find(q.get("client")):
                            return self._send(404, b"")
                        return self._send(200, web_provision.progress(app,q["client"]).encode())
                    from . import web_domains
                    page = web_domains.render(app, q, results=u.path.endswith("/results"))
                    if page is None:
                        return self._send(404, _missing("找不到客戶或文章", "/domains", "返回網域與收錄", "domains"))
                    return self._send(200, page)
                if u.path == "/accounts":
                    return self._send(200, web_accounts.render(app, q))
                if u.path == "/accounts/status":
                    cid = q.get("client")
                    if not app.cfg.find(cid):
                        return self._send(404, b"{}", "application/json")
                    data = json.dumps({"revision": app.accounts.revision(cid)})
                    return self._send(200, data.encode(), "application/json")
                if u.path in ("/clients", "/clients/new", "/clients/edit"):
                    page = app.clients_page(u.path, q)
                    if page:
                        return self._send(200, page)
                    return self._send(404, _missing("找不到客戶", "/clients", "返回客戶清單", "clients"))
                if u.path in (web_publish.EDITOR, web_publish.SETTINGS):
                    if u.path == web_publish.EDITOR and "version_only" in q:
                        ctx = app.publisher.context(q)
                        if ctx:
                            record = publication(app.planner, ctx[1]["id"])
                            version = record["version"]
                            if q["version_only"] == "2":
                                data = {"version": version}
                                return self._send(200, json.dumps(data).encode(), "application/json")
                            return self._send(200, str(version).encode(), "text/plain")
                    page = web_publish.render(app.publisher, u.path, q)
                    if page:
                        return self._send(200, page)
                    return self._send(404, _missing("找不到此客戶或任務", "/plan", "返回壓制規劃", "plan"))
                if u.path == "/plan":
                    case = None
                    if "case_id" in q:
                        if _valid_id(q["case_id"]):
                            case = app.cases.get(int(q["case_id"]))
                        if not case or case["client_id"] != q.get("client") or not app.cfg.find(q.get("client")):
                            return self._send(404, _missing("找不到此客戶的案件"))
                    return self._send(200, plan_page(app.planner, app.cfg.clients, q.get("client"), q.get("msg", ""), _page, case))
                if u.path.startswith("/case/") and _valid_id(u.path[6:]):
                    page = app.case_page(int(u.path[6:]), q)
                    if page:
                        return self._send(200, page)
                if u.path.startswith("/reports/"):
                    report_dir = app.cfg.resolve(app.cfg.settings["report_dir"]).resolve()
                    target = (report_dir / urllib.parse.unquote(u.path[9:])).resolve()
                    db = app.cfg.resolve(app.cfg.settings["db"])
                    private = {db.resolve(), db.with_name("publish-settings.json").resolve(), app.cfg.path.resolve()}
                    if (target.is_file() and report_dir in target.parents and target not in private
                            and app.accounts.root.resolve() not in target.parents
                            and app.direct.root.resolve() not in target.parents
                            and self.auth.root.resolve() not in target.parents
                            and db.with_name("backups").resolve() not in target.parents):
                        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                        if ctype.startswith("text/"):
                            ctype += "; charset=utf-8"
                        return self._send(200, target.read_bytes(), ctype)
                self._send(404, _missing())
            except ConfigChangedError as e:
                self._send(409, _page("設定異動", f"<p>{escape(str(e))}</p>"))
            except Exception as e:
                self._send(500, _page("錯誤", f"<h1>發生錯誤</h1><pre>{escape(repr(e))}</pre>"))

        def _workbench_post(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            port = self.server.server_address[1]
            allowed = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            origin = self.headers.get("Origin") or ""
            if origin and origin not in allowed:
                return self._send(403, _page("拒絕", "<h1>拒絕來自其他網站的請求</h1>"))
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or (path == "/publish/callback" and length > 65536):
                    return self._send(413, b"")
                video = path == web_publish.EDITOR and self.headers.get_content_type() == "multipart/form-data"
                if video:
                    from .video_form import parse_video
                    if origin not in allowed or length > 1026 * 1024**2:
                        return self._send(413 if origin in allowed else 403, b"")
                    app.direct.root.mkdir(mode=0o700, exist_ok=True)
                    form = parse_video(self.rfile, self.headers.get("Content-Type"), length, app.direct.root)
                else:
                    if length > 8 * 1024**2:
                        return self._send(413, b"")
                    raw = self.rfile.read(length).decode("utf-8") if length else ""
            except (ValueError, OSError):
                page = _page("無法讀取表單", "<p>請檢查表單、圖片或影片的格式與檔案大小。</p>")
                if path in FORM_PATHS:
                    return self._form_error(path, {}, page)
                return self._send(400, page)
            if path == "/publish/callback":
                try:
                    body = json.loads(raw)
                    if not isinstance(body, dict) or self.headers.get_content_type() != "application/json":
                        return self._send(400, b"")
                    code = app.publisher.callback(body, self.headers.get("Authorization", ""))
                except (ValueError, RecursionError):
                    code = 400
                return self._send(code, b'{"ok":true}' if code == 200 else b'{"ok":false}', "application/json")
            if not video:
                form = {k: v[-1] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
                form.pop("_video", None)
                form.pop("_image", None)
            try:
                if path == HOSTS:
                    try:
                        return self._redirect(app.post(path, form))
                    except ValueError as exc:
                        from .web_hosts import render as host_page
                        with app_lock:
                            try:
                                page = host_page(app, form, str(exc))
                            except ValueError:
                                page = None
                        return self._form_error(path, form, page or _page("找宿主", f"<p>{escape(str(exc))}</p>", active="plan"))
                    except (OSError, sqlite3.Error):
                        return self._send(500, _page("找宿主", "<p>無法更新本機資料，請先核對最新狀態。</p>"))
                if path == "/domains":
                    from . import web_domains
                    try:
                        return self._redirect(app.post(path, form))
                    except ValueError as exc:
                        with app_lock:
                            page = web_domains.render(app, form, error=str(exc), form=form)
                        return self._form_error(path, form, page or _page("無法更新", "<p>請重新整理頁面。</p>"))
                    except (OSError, sqlite3.Error):
                        return self._send(500, _page("無法更新", "<p>請檢查本機資料後核對最新狀態。</p>"))
                if path in (web_publish.EDITOR, web_publish.SETTINGS, "/accounts"):
                    try:
                        try:
                            to = app.post(path, form)
                        finally:
                            if video:
                                for key in ("_video", "_image"):
                                    if key in form:
                                        form[key].unlink(missing_ok=True)
                    except ValueError as exc:
                        with app_lock:
                            if path == "/accounts":
                                page = web_accounts.render(app, {"client": form.get("client")}, str(exc), form)
                            else:
                                page = web_publish.render(app.publisher, path, form, str(exc), form)
                        return self._form_error(path, form, page or _page("無法更新", f"<p>{escape(str(exc))}</p>"))
                    except (OSError, sqlite3.Error):
                        return self._send(500, _page("發布", "<p>無法更新本機資料。請先查看任務的發布狀態再操作。</p>"))
                    if not to:
                        return self._send(404, _missing("找不到此客戶或任務", "/plan", "返回壓制規劃", "plan"))
                    return self._redirect(to)
                try:
                    to = app.post(path, form)
                except ValueError as e:
                    if path != "/clients":
                        raise
                    with app_lock:
                        route, _ = _form_route(app.cfg, path, form)
                        page = app.clients_page(route, {"client": form.get("client")}, form, str(e))
                    if not page:
                        page = _page("找不到客戶", '<a href="/clients">返回客戶清單</a>', active="clients")
                    return self._form_error(path, form, page)
            except ConfigChangedError as e:
                page = _page("設定異動", f"<p>{escape(str(e))}</p>")
                if path in FORM_PATHS:
                    return self._form_error(path, form, page, 409)
                return self._send(409, page)
            except Exception as e:
                return self._send(500, _page("錯誤", f"<h1>發生錯誤</h1><pre>{escape(repr(e))}</pre>"))
            if to is None:
                return self._send(404, _missing())
            self._redirect(to)

    return Handler


def serve(cfg: Config, port: int, sync_first: bool = True) -> None:
    app = App(cfg)
    if sync_first:
        s = app.cases.sync(app.store, cfg)
        print(f"已同步監控資料：新增 {s['created']} 件、更新 {s['updated']} 件")
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    print(f"處置工作台：http://127.0.0.1:{port}　（Ctrl+C 結束）")
    stop = Event()

    def run_checks():
        while not stop.is_set():
            try:
                app.provision.tick()
                app.content.tick()
            except (OSError, sqlite3.Error, ValueError, ConfigChangedError):
                print("網域或收錄排程暫時無法執行，稍後重試。")
            stop.wait(60)

    Thread(target=run_checks, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已關閉")
    finally:
        stop.set()
        server.server_close()
