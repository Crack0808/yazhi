"""案件總覽和排名走勢。歷史排名僅來自目前監控的關鍵字。"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from html import escape
from itertools import groupby
from urllib.parse import urlencode, urlsplit

from .cases import OPEN_STATUSES, STATUSES, Cases
from .classify import normalize_url
from .config import Config, active_keywords
from .routes import ROUTES, recommend
from .store import Store
from .ui import icon

DAYS = 14


def status_chip(status: str) -> str:
    return f'<span class="st {escape(status)}">{escape(STATUSES.get(status, status))}</span>'


def _history(store: Store, clients: list, rows: list) -> tuple:
    """以最近監控日為終點，取各詞每天最後一筆快照，再對同一網址取最佳排名。"""
    wanted = defaultdict(set)
    for case in rows:
        wanted[case["client_id"]].add(case["key"])
    snapshots = []
    for client in clients:
        for keyword in active_keywords(client):
            runs = store.conn.execute(
                "SELECT id, fetched_at FROM runs WHERE client_id=? AND keyword=? "
                "ORDER BY fetched_at DESC, id DESC", (client["id"], keyword),
            )
            last_day = None
            for run in runs:
                day = date.fromisoformat(run["fetched_at"][:10])
                if last_day and (last_day - day).days >= DAYS:
                    break
                if not last_day:
                    last_day = day
                if not snapshots or snapshots[-1][:3] != (client["id"], keyword, day):
                    snapshots.append((client["id"], keyword, day, run["id"], run["fetched_at"]))
                if not wanted[client["id"]]:
                    break
    if not snapshots:
        return "", {}
    latest = max(s[-1] for s in snapshots)
    start = date.fromisoformat(latest[:10]) - timedelta(days=DAYS - 1)
    series = defaultdict(lambda: [None] * DAYS)
    for client_id, _, day, run_id, _ in snapshots:
        i = (day - start).days
        if i < 0 or not wanted[client_id]:
            continue
        for url, rank in store.conn.execute("SELECT url, rank FROM results WHERE run_id=?", (run_id,)):
            key = normalize_url(url)
            if key in wanted[client_id]:
                values = series[(client_id, key)]
                values[i] = min(values[i] or rank, rank)
    return latest, series


def _trend(values: list, case_id: int) -> str:
    valid = [v for v in values if v]
    if not valid:
        return '<span class="quiet">—</span>'
    if len(valid) == 1:
        return f'<span class="single" title="近 {DAYS} 天僅有一天上榜，排名第 {valid[0]} 名">單日紀錄</span>'
    low, high = min(valid), max(valid)
    desc = escape("近 14 天每日最佳排名（由舊到新） " + "、".join(str(v or "—") for v in values))
    color_id = f"trend-{case_id}"
    chart = [
        f'<svg viewBox="0 0 100 32" class="spark" role="img" aria-label="{desc}"><title>{desc}</title>'
        f'<defs><linearGradient id="{color_id}" x2="0" y2="1">'
        '<stop stop-color="currentColor" stop-opacity=".19"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/>'
        '</linearGradient></defs>'
    ]
    # 快照缺失處不連線。各折線段以水平切線相接，避免曲線超過實際高低點。
    for present, points in groupby(enumerate(values), lambda pair: pair[1] is not None):
        if not present:
            continue
        path = []
        for i, rank in points:
            x = 3 + i * 94 / (DAYS - 1)
            y = 16 + 20 * (rank - (low + high) / 2) / max(3, high - low)
            if path:
                mid = (prev_x + x) / 2
                path.append(f"C{mid:.1f} {prev_y:.1f} {mid:.1f} {y:.1f} {x:.1f} {y:.1f}")
            else:
                first = x
                path.append(f"M{x:.1f} {y:.1f}")
            prev_x, prev_y = x, y
        line = "".join(path)
        chart.append(f'<path fill="url(#{color_id})" d="{line}V32H{first:.1f}Z"/>'
                     f'<path fill="none" stroke="currentColor" stroke-width="1.8" d="{line}"/>'
                     f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.5" fill="currentColor"/>')
    return "".join(chart) + "</svg>"


def _source(case: dict) -> tuple:
    host = (urlsplit(case["url"]).hostname or "").removeprefix("www.")
    if "熱門新聞" in case["blocks"] or any(s in host for s in ("news", "daily", "media")):
        glyph = "news"
    elif "討論和論壇" in case["blocks"] or any(s in host for s in ("forum", "ptt", "dcard", "reddit", "talk")):
        glyph = "chat"
    else:
        glyph = "globe"
    return host, glyph


def _case_row(c: dict, client_name: str, series: dict, target: int) -> str:
    host, glyph = _source(c)
    case_id, number = c["id"], c["latest_rank"]
    blocks = "".join(f'<span class="block-tag">{escape(b)}</span>' for b in c["blocks"])
    rank = '<span class="quiet">—</span>'
    if c["in_serp"] and number:
        cls = "hot" if number <= min(3, target) else ""
        rank = f'<strong class="position {cls}"><small>#</small>{number}</strong>'
    elif not c["in_serp"]:
        rank = '<span class="gone">已離榜</span>' if c["keywords"] else '<span class="quiet">已停監</span>'
    recs = recommend(c["triage"])
    route = f'<span class="route-label">{escape(ROUTES[recs[0][0]]["name"])}</span>' if recs else ""
    when = escape(c["updated_at"][:16].replace("T", " ").replace("-", "/"))
    trend = _trend(series.get((c["client_id"], c["key"]), []), case_id)
    return (
        f'<tr data-rank="{number if c["in_serp"] and number else ""}" data-date="{escape(c["updated_at"])}" '
        f'data-keywords="{escape(" ".join(c["keywords"]))}">'
        f'<td class="result"><div class="result-inner"><span class="origin {glyph}">{icon(glyph,20)}</span>'
        f'<div class="result-text"><a class="case-name" href="/case/{case_id}">{escape(c["title"] or c["url"])}</a>'
        f'<div class="source-line"><a title="{escape(c["url"])}" href="{escape(c["url"])}" target="_blank" rel="noopener">'
        f'{escape(host or c["url"])}{icon("up-right",13)}</a>{blocks}</div></div></div></td>'
        f'<td class="customer">{escape(client_name)}</td>'
        f'<td class="ranking">{rank}</td><td class="history">{trend}</td>'
        f'<td class="stage">{status_chip(c["status"])}{route}</td>'
        f'<td class="updated"><time datetime="{escape(c["updated_at"])}">{when}</time></td>'
        f'<td class="drill">{icon("chevron",17)}</td></tr>'
    )


def case_index(store: Store, cfg: Config, cases: Cases, q: dict) -> str:
    cid, status = q.get("client") or None, q.get("status", "open")
    clients = [c for c in cfg.clients if not cid or c["id"] == cid]
    names = {c["id"]: c["name"] for c in clients}
    all_cases = cases.list(cid)
    opened = [c for c in all_cases if c["status"] in OPEN_STATUSES]
    rows = opened if status == "open" else [c for c in all_cases if not status or c["status"] == status]
    latest, series = _history(store, clients, rows)

    def picker(field, selected, choices, glyph, label):
        options = ""
        for key, text in choices:
            params = {"client": cid or "", "status": status, field: key}
            cls = "on" if selected == key else ""
            options += f'<a class="{cls}" href="/?{escape(urlencode(params))}">{escape(text)}</a>'
        if field == "client":
            link = "/clients" + ("?" + urlencode({"client": cid}) if cid else "")
            options += (f'<a class="manage-client" href="{escape(link)}">{icon("clients",16)}管理客戶與關鍵字</a>'
                        f'<a class="manage-client" href="/clients/new">{icon("plus",16)}新增客戶</a>')
        current = dict(choices).get(selected, label)
        return (f'<details class="pop pick {field}-pick"><summary aria-label="{label}，{escape(current)}">'
                f'{icon(glyph,17)}<span>{escape(current)}</span>{icon("down",15)}</summary>'
                f'<div class="popup">{options}</div></details>')

    client_filter = picker("client", cid or "", [("", "全部客戶")] + [(c["id"], c["name"]) for c in cfg.clients],
                           "clients", "切換客戶")
    status_filter = picker("status", status, [("open", "未結案"), ("", "全部")] + list(STATUSES.items()),
                           "filter", "篩選狀態")
    count_in_target = sum(1 for c in opened if c["in_serp"] and c["latest_rank"] and c["latest_rank"] <= cfg.target)
    metrics = (
        ("case", "未結案件", len(opened)),
        ("inbox", "待分流", sum(c["status"] == "new" for c in opened)),
        ("target", f"前 {cfg.target} 名內", count_in_target),
        ("done", "已移除或結案", len(all_cases) - len(opened)),
    )
    summary = "".join(
        f'<div class="metric"><dt><span class="metric-mark {glyph}">{icon(glyph,23)}</span>{label}</dt>'
        f'<dd>{count}</dd></div>' for glyph, label, count in metrics
    )
    when = "最近監控 " + latest[:16].replace("T", " ").replace("-", "/") if latest else "尚無監控資料"
    tbody = "".join(_case_row(c, names.get(c["client_id"], c["client_id"]), series, cfg.target) for c in rows)
    empty = "沒有符合條件的案件" if all_cases else "尚無案件"
    hint = (f'<a href="/?{escape(urlencode({"client": cid or "", "status": ""}))}">查看全部案件</a>'
            if all_cases else "抓取監控資料後，按「從監控同步」更新案件。")
    if not cfg.clients:
        empty = "尚無客戶"
        hint = '<a href="/clients/new">新增第一位客戶與監控關鍵字</a>'
    elif not all_cases and not latest:
        url = "/clients" + ("?" + urlencode({"client": cid}) if cid else "")
        hint = f'<a href="{escape(url)}">管理客戶與關鍵字</a>，抓取後即可查看案件。'
    toolbar = (
        f'<div class="case-toolbar"><div class="case-headline"><h2>案件清單 <span id="result-count" aria-live="polite">{len(rows)}</span></h2>'
        '<select aria-label="案件排序" id="case-sort" hidden>'
        '<option value="rank-asc">排名由前到後</option><option value="rank-desc">排名由後到前</option>'
        '<option value="date-desc">最近更新優先</option><option value="date-asc">最早更新優先</option>'
        '</select></div>'
        '<div class="case-controls"><label class="search-box">'
        f'{icon("search",18)}<input id="case-query" type="search" aria-label="搜尋案件" placeholder="搜尋標題、網址或關鍵字">'
        f'<kbd>/</kbd></label>{status_filter}</div></div>'
    )
    return (
        f'<div class="page-heading cases-heading"><div><h1>案件工作台</h1><p>{icon("clock",15)}{when}</p></div>'
        f'<div class="case-actions">{client_filter}<form method="post" action="/sync" data-busy="同步中">'
        f'<button class="primary" title="使用已抓取的監控結果更新案件與排名">{icon("refresh",17)}從監控同步</button>'
        f'</form></div></div><dl class="metrics">{summary}</dl>'
        f'<section class="card case-list">{toolbar}'
        '<table class="cases"><thead><tr><th>負面結果</th><th>客戶</th>'
        f'<th aria-sort="ascending"><button data-sort="rank">目前排名{icon("sort",14)}</button></th>'
        '<th title="最近監控日起 14 天內的每日最佳排名">排名趨勢 <small>14 天</small></th>'
        f'<th>處置狀態</th><th><button data-sort="date">最後更新{icon("sort",14)}</button></th>'
        f'<th></th></tr></thead><tbody>{tbody}</tbody></table>'
        f'<div class="list-empty" {"" if not rows else "hidden"}>{icon("inbox",32)}<h3>{empty}</h3>{hint}</div>'
        '</section>'
    )
