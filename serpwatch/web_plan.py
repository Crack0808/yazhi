"""處置工作台的「壓制規劃」頁。"""
from __future__ import annotations

import urllib.parse
from html import escape
from typing import Any, Dict, List, Optional

from .config import active_keywords
from .plan import PLATFORMS, TASK_KINDS, TASK_STATUSES, Planner
from .publishing import LABELS as PUBLISH_LABELS, publication
from .ui import STATIC, icon

LABEL_TEXT = {"owned": "可控", "positive": "正面", "neutral": "中性", "negative": "負面"}
COVERAGE = {
    "ranked": ("已達標", "positive"),
    "ranked_out": ("目標範圍外", "owned"),
    "account": ("有帳號，尚未上榜", "owned"),
    "others": ("只有他人內容", "neutral"),
    "missing": ("未建立", "negative"),
}
COVERAGE_ORDER = {"missing": 0, "account": 1, "ranked_out": 2, "others": 3, "ranked": 4}
SPEED_ORDER = {"快": 0, "中": 1, "慢": 2}
PLATFORM_NAME = {p["id"]: p["name"] for p in PLATFORMS}


def publish_url(cid: str, task_id=None, case_id=None, settings=False) -> str:
    params = {"client": cid}
    if task_id:
        params["task"] = str(task_id)
    if case_id:
        params["case_id"] = str(case_id)
    return ("/plan/publish/settings" if settings else "/plan/publish") + "?" + urllib.parse.urlencode(params)


def plan_url(client_id: str, case_id: Optional[int] = None, msg: str = "") -> str:
    params = {"client": client_id}
    if case_id is not None:
        params["case_id"] = str(case_id)
    if msg:
        params["msg"] = msg
    return "/plan?" + urllib.parse.urlencode(params)


def _hidden(**kw: Any) -> str:
    return "".join(f"<input type=\"hidden\" name=\"{k}\" value=\"{escape(str(v))}\">" for k, v in kw.items())


def _rank_move(task: Dict[str, Any], depth: int) -> str:
    if task["status"] == "dropped":
        return "<span class=\"muted\">已停止追蹤</span>"
    if not task["url"]:
        return "<span class=\"muted\">尚未上線</span>"
    if task.get("keyword_inactive"):
        return "<span class=\"muted\">關鍵字已停止監控</span>"
    if task.get("awaiting_fetch"):
        return '<span class="muted">等待發布後首次抓取</span>'
    start = f"#{task['start_rank']}" if task["start_rank"] else f"{depth} 名外"
    now = f"#{task['current_rank']}" if task["current_rank"] else f"{depth} 名外"
    d = ""
    if task["start_rank"] and task["current_rank"]:
        diff = task["start_rank"] - task["current_rank"]
        if diff:
            d = f" <span class=\"{'up' if diff > 0 else 'down'}\">{'↑' if diff > 0 else '↓'}{abs(diff)}</span>"
    elif task["current_rank"] and not task["start_rank"]:
        d = " <span class=\"up\">新進</span>"
    kw = f"<span class=\"muted\">{escape(task['rank_keyword'])}</span>" if task["rank_keyword"] else ""
    return f"{start} → <b>{now}</b>{d}{kw}"


def _keyword_card(k: Dict[str, Any], target: int, depth: int, back: str) -> str:
    trend = ""
    if k["trend"]:
        date, first, last = k["trend"]
        trend = f'<span class="muted">{escape(date)} 至今 · 負面 {first} → {last}</span>'
    negatives = {r["rank"]: r for r in k["negatives"]}
    strip = ""
    if 1 < target <= 200:
        # 一格代表一名，超過 200 名時改看下方的精確排名清單。
        spacing = "" if target <= 40 else " dense" if target <= 100 else " compact"
        segments = "".join(
            f'<i class="hit" title="#{n} {escape(negatives[n]["title"])}"></i>'
            if n in negatives else f'<i title="#{n}"></i>' for n in range(1, target + 1)
        )
        strip = (
            f'<div class="plan-ranks{spacing}" aria-hidden="true">{segments}</div>'
            f'<div class="plan-ranks-legend"><span>第 1 名</span><span><i></i>負面位置</span><span>第 {target} 名</span></div>'
        )
    lists = ""
    if negatives:
        results = "".join(
            f'<div class="plan-result"><b>#{rank}</b><span>{escape(r["title"])}</span></div>'
            for rank, r in negatives.items()
        )
        lists += f'<details><summary>負面自然結果 · {len(negatives)}{icon("chevron", 15)}</summary>{results}</details>'
    if k["neg_blocks"]:
        items = "".join(
            f'<div class="plan-result"><b>{escape(b["name"])}</b><span>{escape(b["title"])}</span></div>'
            for b in k["neg_blocks"]
        )
        lists += (
            f'<details><summary>特殊區塊與搜尋建議 · {len(k["neg_blocks"])}{icon("chevron", 15)}</summary>{items}'
            '<p class="muted">新聞及影片可透過新內容改善。搜尋建議不計入自然排名缺口。</p></details>'
        )

    candidates = []
    if k["need"]:
        for r in k["candidates"]:
            if r.get("task"):
                t = r["task"]
                action = f'<a href="#task-{t["id"]}">任務 · {escape(TASK_STATUSES[t["status"]])}</a>'
            else:
                action = (
                    '<form method="post" action="/plan/task">' + back
                    + _hidden(kind="boost", keyword=k["keyword"], url=r["url"], title=f"強化：{r['title']}")
                    + '<button>建立強化任務</button></form>'
                )
            candidates.append(
                f'<div class="plan-candidate"><b>#{r["rank"]}</b><div>'
                f'<a href="{escape(r["url"])}" target="_blank" rel="noopener">{escape(r["title"])}</a>'
                f'<div class="muted">{LABEL_TEXT[r["label"]]} · 距目標 {r["rank"] - target} 名</div>'
                f'<div class="muted">{escape(r["url"])}</div></div>{action}</div>'
            )
    if candidates:
        lists += (
            f'<details open><summary>可強化頁面 · {len(candidates)}{icon("chevron", 15)}</summary>'
            + "".join(candidates) + "</details>"
        )
    if not k["need"]:
        suggestion = f'前 {target} 名目前沒有負面的自然結果。'
    elif k["shortfall"]:
        suggestion = f'尚缺 {k["shortfall"]} 個頁面，<a href="#platforms">查看平台缺口</a>。'
        if not candidates and depth > target:
            suggestion = f'第 {target + 1}–{depth} 名沒有候選頁面。' + suggestion
    else:
        suggestion = "現有候選頁面足夠，可優先強化排名靠前的頁面。"
    negative_class = "gap-negative" if k["need"] else ""
    return (
        f'<article class="plan-kw"><div class="plan-keytop"><h3>{escape(k["keyword"])}</h3>{trend}</div>'
        f'<dl><div><dt>目標內負面</dt><dd class="{negative_class}">{k["need"]}</dd></div>'
        f'<div><dt>候選頁面</dt><dd>{len(k["candidates"])}</dd></div>'
        f'<div><dt>需新增頁面</dt><dd class="gap-short">{k["shortfall"]}</dd></div></dl>'
        f'{strip}{lists}<p class="plan-next">{suggestion}</p></article>'
    )


def _platforms(coverage: List[Dict[str, Any]], back: str) -> str:
    rows = []
    for p in sorted(coverage, key=lambda p: (COVERAGE_ORDER[p["state"]], SPEED_ORDER[p["speed"]])):
        text, chip = COVERAGE[p["state"]]
        rank = p["any_best"] if p["state"] == "others" else p["own_best"]
        where = f" #{rank}" if rank else ""
        if p["open_tasks"]:
            action = f'<a href="#tasks">已有 {p["open_tasks"]} 個任務</a>'
        elif p["state"] == "ranked":
            action = ""
        else:
            action = (
                '<form method="post" action="/plan/task">' + back
                + _hidden(kind="new", platform=p["id"], title=f"新增：{p['name']}")
                + '<button>建立新增任務</button></form>'
            )
        rows.append(
            f'<tr><td><b>{escape(p["name"])}</b><div class="muted">{escape(p["note"])}</div></td>'
            f'<td><span class="chip {chip}">{text}{where}</span></td>'
            f'<td data-label="速度">{escape(p["speed"])}</td><td data-label="成本">{escape(p["effort"])}</td>'
            f'<td>{action}</td></tr>'
        )
    return (
        '<div class="table-wrap"><table class="plan-platforms"><thead><tr><th>平台</th><th>目前狀況</th>'
        '<th>上榜速度</th><th>投入成本</th><th>任務</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def _task_editor(t: Dict[str, Any], depth: int, back: str, case: Optional[Dict[str, Any]]) -> str:
    status_opts = "".join(
        f'<option value="{k}"{" selected" if t["status"] == k else ""}>{escape(v)}</option>'
        for k, v in TASK_STATUSES.items()
    )
    meta = [TASK_KINDS.get(t["kind"], t["kind"]), PLATFORM_NAME.get(t["platform"], t["platform"]), t["keyword"]]
    related = "".join(
        f'<a href="/case/{c["id"]}#tasks" title="{escape(c["title"])}">案件 #{c["id"]}</a>' for c in t["cases"]
    )
    link_button = ""
    if case and not any(c["id"] == case["id"] for c in t["cases"]):
        link_button = '<button name="action" value="link">儲存並關聯此案</button>'
    pub = t.get("publication", {})
    state = pub.get("state", "")
    dest = escape(publish_url(t["client_id"], t["id"], case["id"] if case else None))
    label = {"pending": "查看進度", "published": "查看發布結果", "uploaded": "查看上傳結果", "failed": "檢查並重試",
             "draft": "繼續編輯"}.get(state, "撰寫與發布")
    locked = state == "pending" or (state == "published" and not pub["synced"])
    tag = f'<span class="chip pub-{state}">{PUBLISH_LABELS[state]}</span>' if state else ""
    if pub.get("account_label"):
        tag += f'<span class="muted" title="{escape(pub["account_label"])}">{escape(pub["account_label"].split(" · ")[0])}</span>'
    if state == "published":
        tag += f'<a href="{dest}#effects">查看成效</a>'
    if not state and (t["status"] in ("done", "dropped", "live") or (t["kind"] == "new" and t["url"])):
        label = ""
    compose = f'<a href="{dest}" class="btn primary">{icon("edit",16)}{label}</a>' if label else ""
    lock = " disabled" if locked else ""
    readonly = " readonly" if state == "published" else ""
    if locked:
        link_button = link_button.replace("儲存並關聯此案", "關聯此案")
    save = "" if locked else "<button>儲存</button>"
    disclosure = " open" if case and link_button else ""
    unlinked = '<p class="muted">此任務尚未關聯目前案件，發布結果只會記錄在已關聯的案件。</p>' if disclosure else ""
    return (
        f'<form id="task-{t["id"]}" method="post" action="/plan/task/{t["id"]}" class="plan-edit">{back}'
        f'{_hidden(pub_version=pub.get("version", 0))}'
        f'<div class="plan-meta"><strong>#{t["id"]}</strong>{escape(" · ".join(filter(None, meta)))}{related}'
        f'<div class="plan-progress">排名變化 {_rank_move(t, depth)}</div></div>'
        f'<div class="task-pub"><div><strong>{escape(t["title"])}</strong>{tag}'
        f'<span class="muted">{escape(TASK_STATUSES[t["status"]])} {escape(t["owner"])} {escape(t["due"])}</span></div>'
        f'{compose}</div>{unlinked}'
        f'<details class="task-settings"{disclosure}><summary>任務設定與手動追蹤{icon("down",15)}</summary>'
        f'<fieldset class="plan-edit-grid"{lock}>'
        f'<label>任務名稱<textarea class="plan-name" name="title" rows="1" required>{escape(t["title"])}</textarea></label>'
        f'<label>負責人<input type="text" name="owner" value="{escape(t["owner"])}" placeholder="尚未指派"></label>'
        f'<label class="plan-due">預計完成<input type="date" name="due" value="{escape(t["due"])}"></label>'
        f'<label>狀態<select name="status">{status_opts}</select></label>'
        f'<label class="plan-url">網址<input type="text" name="url" value="{escape(t["url"])}" placeholder="發布成功後自動填入"{readonly}></label>'
        f'</fieldset><div class="plan-actions">{save}{link_button}</div></details></form>'
    )


def plan_page(planner: Planner, clients: List[Dict[str, Any]], cid: Optional[str], msg: str, page,
              case: Optional[Dict[str, Any]] = None) -> bytes:
    if not clients:
        return page("壓制規劃", '<h1>壓制規劃</h1><p class="empty">請先<a href="/clients/new">新增客戶與關鍵字</a>。</p>', msg, active="plan")
    client = next((c for c in clients if c["id"] == cid), clients[0])
    data = planner.analyze(client)
    client_name = escape(client["name"])
    switch = ""
    if len(clients) > 1:
        links = "".join(
            f'<a href="{escape(plan_url(c["id"]))}"'
            + (' class="on" aria-current="true"' if c["id"] == client["id"] else "") + f'>{escape(c["name"])}</a>'
            for c in clients
        )
        switch = (
            f'<details class="plan-clients pop pick"><summary>{icon("clients", 17)}切換客戶{icon("down", 15)}</summary>'
            f'<nav class="popup" aria-label="客戶">{links}</nav></details>'
        )
    back = _hidden(client=client["id"])
    context = task_context = ""
    if case:
        back += _hidden(case_id=case["id"])
        case_link = f'<a href="/case/{case["id"]}#tasks">案件 #{case["id"]}　{escape(case["title"])}</a>'
        task_context = f'<p class="plan-meta">{icon("link", 15)}{case_link}</p>'
        context = (
            f'<aside class="plan-context"><div>{case_link}'
            '<div class="muted">新任務將自動關聯此案，也可<a href="#tasks">關聯既有任務</a>。</div></div>'
            f'<a class="btn" href="{escape(plan_url(client["id"]))}">退出案件規劃</a></aside>'
        )
    keywords, coverage, tasks = data["keywords"], data["coverage"], data["tasks"]
    target, depth = data["target"], data["depth"]
    manage_url = "/clients?" + urllib.parse.urlencode({"client": client["id"]})
    setup = escape(publish_url(client["id"], case_id=case["id"] if case else None, settings=True))
    accounts = escape("/accounts?" + urllib.parse.urlencode({"client": client["id"]}))
    monitored = active_keywords(client)
    kw_cards = "".join(_keyword_card(k, target, depth, back) for k in keywords)
    if not kw_cards:
        hint = "尚無監控資料，請先抓取這位客戶的關鍵字。" if monitored else "尚未設定監控關鍵字。"
        kw_cards = f'<p class="empty">{hint}</p>'
    editors = "".join(_task_editor(t, depth, back, case) for t in tasks)
    if not editors:
        editors = '<p class="empty">尚無任務，可從候選頁面或平台缺口建立，或直接新增自訂任務。</p>'
    kw_select = "".join(f'<option value="{escape(kw)}">{escape(kw)}</option>' for kw in monitored)
    plat_select = "".join(f'<option value="{p["id"]}">{escape(p["name"])}</option>' for p in PLATFORMS)
    add_form = (
        '<form method="post" action="/plan/task" class="plan-create" id="new-task">' + back + _hidden(kind="new")
        + '<h3>自訂任務</h3><label>任務名稱<input type="text" name="title" placeholder="例如：發布年度合作新聞稿" required></label>'
        f'<label>關鍵字<select name="keyword"><option value="">不指定</option>{kw_select}</select></label>'
        f'<label>平台<select name="platform"><option value="">不指定</option>{plat_select}</select></label>'
        '<button class="primary">新增</button></form>'
    )
    body = (
        '<div class="planning"><div class="page-heading"><div><h1>壓制規劃</h1>'
        f'<p>{client_name} · 目標是讓每個關鍵字的前 {target} 名都沒有負面自然結果。</p></div>'
        f'<div class="plan-tools">{switch}<a class="btn" href="{accounts}">{icon("account",16)}媒體帳號</a>'
        f'<a class="btn" href="{setup}">{icon("link",16)}進階串接</a>'
        f'<a class="btn primary" href="#new-task">{icon("plus", 17)}新增任務</a></div>'
        f'</div>{context}<nav class="plan-anchor" aria-label="前往規劃區塊">'
        f'<a href="#keywords">{icon("target", 16)}關鍵字缺口<b>{len(keywords)}</b></a>'
        f'<a href="#platforms">{icon("layers", 16)}平台缺口<b>{len(coverage)}</b></a>'
        f'<a href="/plan/hosts?client={urllib.parse.quote(client["id"],safe="")}&amp;tab=tavily">{icon("search",16)}找宿主</a>'
        f'<a href="#tasks">{icon("list", 16)}壓制任務<b>{len(tasks)}</b></a></nav>'
        '<section class="card" id="keywords"><div class="plan-title"><h2>關鍵字缺口</h2>'
        f'<span class="muted">前 {target} 名的負面結果，優先用目標範圍外的可控或正面頁面取代。'
        f'<a href="{escape(manage_url)}">管理關鍵字</a></span></div>'
        f'<div class="plan-keywords">{kw_cards}</div></section>'
        '<section class="card" id="platforms"><div class="plan-title"><h2>平台缺口</h2>'
        '<span class="muted">依平台覆蓋狀況與上榜速度排序</span></div>'
        f'{_platforms(coverage, back)}</section>'
        '<section class="card" id="tasks"><div class="plan-title"><h2>壓制任務</h2>'
        f'<span class="muted">選擇<a href="{accounts}">媒體帳號</a>，撰寫並發布，取得網址後自動追蹤排名。</span></div>'
        f'{task_context}{editors}{add_form}</section></div>'
    )
    style = (STATIC / "plan.css").read_text(encoding="utf-8")
    return page(f"{client['name']} 壓制規劃", f"<style>{style}</style>{body}", msg, active="plan", client_id=client["id"])


def plan_post(planner: Planner, clients: List[Dict[str, Any]], path: str, form: Dict[str, str]) -> Optional[str]:
    client = next((c for c in clients if c["id"] == form.get("client")), None)
    if not client:
        return None
    case_id = None
    if "case_id" in form:
        if not form["case_id"].isdecimal():
            return None
        case_id = int(form["case_id"])
        case = planner.cases.get(case_id)
        if not case or case["client_id"] != client["id"]:
            return None
    ranks = planner.analyze(client)["ranks"]
    if path == "/plan/task":
        title = form.get("title", "").strip()
        kind = form.get("kind", "new")
        if not title or kind not in TASK_KINDS:
            return None
        task_id = planner.add(client, kind, title, form.get("keyword", ""), form.get("url", "").strip(),
                              form.get("platform", ""), ranks, case_id=case_id)
        msg = f"已建立任務：{title}"
        if case_id is not None:
            msg += f"（已關聯案件 #{case_id}）"
    else:
        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[:2] != ["plan", "task"] or not parts[2].isdecimal():
            return None
        task_id = int(parts[2])
        task = planner.get(task_id)
        if not task or task["client_id"] != client["id"]:
            return None
        link = form.get("action") == "link"
        if link and case_id is None:
            return None
        pub = publication(planner, task_id)
        if pub["version"] and str(pub["version"]) != form.get("pub_version"):
            return plan_url(client["id"], case_id, "發布狀態已變更，請重新確認任務。") + f"#task-{task_id}"
        locked = pub["state"] == "pending" or (pub["state"] == "published" and not pub["synced"])
        if locked and not link:
            return plan_url(client["id"], case_id, "請先確認發布結果。") + f"#task-{task_id}"
        if pub["state"] == "published":
            form = {k: v for k, v in form.items() if k != "url"}
        if not locked:
            planner.update(task["id"], client, form, ranks)
        msg = "任務已更新"
        if link:
            planner.set_case_link(case_id, task_id, True)
            msg += f"，已關聯案件 #{case_id}"
    return plan_url(client["id"], case_id, msg) + f"#task-{task_id}"
