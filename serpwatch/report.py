from __future__ import annotations

import json
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional

from .analyze import analyze_client
from .cases import Cases
from .config import Config, active_keywords
from .notify import LEVEL_META
from .store import Store
from .ui import document, icon

LABEL_TEXT = {"owned": "可控", "positive": "正面", "neutral": "中性", "negative": "負面"}
SOURCE_TEXT = {"manual": "人工", "task": "壓制任務", "owned": "自有網域", "rule": "規則・未審", "default": "預設・未審"}
FEATURE_TEXT = {
    "knowledge_graph": "知識面板",
    "answer_box": "精選摘要",
    "top_stories": "熱門新聞",
    "inline_videos": "影片",
    "discussions_and_forums": "討論和論壇",
    "related_questions": "其他人也問了",
    "local_results": "地圖",
    "inline_images": "圖片",
}
FULL_TABLE_EXTRA = 10  # 完整排名表在目標範圍後多顯示幾筆，其餘收合
MAX_SERIES = 4
STATUS_TEXT = {
    "new": "待分流", "working": "處理中", "submitted": "已提交", "waiting": "等待回覆",
    "removed": "已移除", "rejected": "被拒絕", "suppress": "轉壓制", "closed": "結案",
}

CSS = (Path(__file__).parent / "static" / "report.css").read_text(encoding="utf-8")

CHART_JS = """
const panels = document.querySelectorAll('.report-panel');
const tabs = document.querySelectorAll('.report-tabs a');
function showKeyword() {
  const key = Array.from(panels).find(p => '#' + p.id === location.hash) || panels[0];
  if (!key) return;
  panels.forEach(p => p.classList.toggle('inactive', p !== key));
  tabs.forEach(t => t.setAttribute('aria-current', t.hash === '#' + key.id ? 'page' : 'false'));
}
showKeyword();
window.addEventListener('hashchange', showKeyword);

document.querySelectorAll('.rank-chart').forEach(box => {
  const data = JSON.parse(box.dataset.chart);
  const line = box.querySelector('.cursor');
  const tip = box.querySelector('.readout');
  const values = tip.querySelectorAll('strong');
  const last = data.dates.length - 1;
  let index = last;
  function show(i) {
    index = Math.min(last, Math.max(0, i));
    const x = index / last;
    line.hidden = tip.hidden = false;
    line.style.left = (x * 100) + '%';
    tip.querySelector('time').textContent = data.dates[index];
    values.forEach((v, j) => {
      const rank = data.series[j][index];
      v.textContent = rank == null ? data.outside : '#' + rank;
    });
    const gap = x > 0.5 ? -tip.offsetWidth - 12 : 12;
    tip.style.left = Math.max(0, Math.min(box.clientWidth - tip.offsetWidth, x * box.clientWidth + gap)) + 'px';
  }
  function move(e) {
    const rect = box.getBoundingClientRect();
    show(Math.round((e.clientX - rect.left) / rect.width * last));
  }
  function hide() { line.hidden = tip.hidden = true; }
  box.addEventListener('pointermove', move);
  box.addEventListener('pointerdown', move);
  box.addEventListener('pointerleave', e => { if (e.pointerType !== 'touch') hide(); });
  box.addEventListener('blur', hide);
  box.addEventListener('keydown', e => {
    if (e.key === 'Escape') hide();
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      show(tip.hidden ? last : index + (e.key === 'ArrowLeft' ? -1 : 1));
    }
  });
});
"""


def _page(title: str, body: str, with_js: bool = False) -> str:
    return document(title, body, active="reports", css=CSS, js=CHART_JS if with_js else "")


def _delta_html(r: Dict[str, Any], has_prev: bool) -> str:
    if not has_prev:
        return "<span class=\"muted\">—</span>"
    if r["prev_rank"] is None:
        return "<span class=\"muted\">新進</span>"
    d = r["delta"]
    if d == 0:
        return "<span class=\"muted\">0</span>"
    good = (d > 0) == (r["label"] != "negative")
    cls = "up" if good else "down"
    arrow = "↑" if d > 0 else "↓"
    return f"<span class=\"{cls}\">{arrow}{abs(d)}</span>"


def _chart(a: Dict[str, Any]) -> str:
    hist = a["history"]
    if len(hist) < 2:
        return "<p class=\"empty\">至少需要兩次抓取才會畫出趨勢。</p>"
    target, depth = a["target"], a["depth"]
    series_src = a["negatives"][:MAX_SERIES]
    if not series_src:
        return f"<p class=\"empty\">目前前 {depth} 名沒有負面結果。</p>"
    n = len(hist)
    series = [[h["ranks"].get(r["key"]) for h in hist] for r in series_src]
    top = max([target] + [v for line in series for v in line if v])
    ymax = max(top, min(depth, top + 2))
    step = next((v for v in (2, 5, 10, 20, 50, 100) if ymax <= v * 6), max(1, ymax // 5))

    def y(rank: float) -> float:
        return (rank - 1) * 100 / (ymax - 1)

    axis = "".join(
        f'<span class="rank-grid" style="top:{y(rank):.2f}%"><span>#{rank}</span></span>'
        for rank in [1] + list(range(step, ymax + 1, step))
    )
    ticks = min(n, 6)
    for i in range(ticks):
        j = round(i * (n - 1) / (ticks - 1))
        axis += (f'<span class="rank-date" style="left:{j * 100 / (n - 1):.2f}%">'
                 f'{escape(hist[j]["date"][5:])}</span>')
    if target < ymax:
        axis += (f'<span class="rank-boundary" style="top:{y(target + .5):.2f}%">'
                 f'<span>目標 #{target}</span></span>')

    paths, points, labels, readout = [], [], [], []
    for idx, (result, ranks) in enumerate(zip(series_src, series), 1):
        # 斷開未上榜的區間，避免跨越缺失資料畫出連線。
        path, cmd = [], "M"
        for j, rank in enumerate(ranks):
            if rank is None:
                cmd = "M"
                continue
            x, yy = j * 100 / (n - 1), y(rank)
            path.append(f"{cmd}{x:.2f},{yy:.2f}")
            if j == n - 1 or (cmd == "M" and ranks[j + 1] is None):
                points.append(f'<i class="rank-point" style="left:{x:.2f}%;top:{yy:.2f}%;background:var(--s{idx})"></i>')
            cmd = "L"
        paths.append(f'<path d="{" ".join(path)}" stroke="var(--s{idx})" vector-effect="non-scaling-stroke"/>')
        title = escape(result["title"] or result["url"])
        dot = f'<i class="series-dot" style="background:var(--s{idx})"></i>'
        labels.append(f'<li>{dot}<b>#{result["rank"]}</b><span title="{title}">{title}</span></li>')
        readout.append(f'<div>{dot}<span>{title}</span><strong></strong></div>')

    payload = escape(json.dumps({"dates": [h["fetched_at"][:16].replace("T", " ") for h in hist],
                                 "series": series, "outside": f"{depth} 名外"}, ensure_ascii=False))
    return (
        f'<div class="rank-chart" tabindex="0" role="group" aria-label="負面結果排名走勢，使用方向鍵查看排名" data-chart="{payload}">'
        f'{axis}<svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">{"".join(paths)}</svg>'
        f'{"".join(points)}<div class="cursor" hidden></div>'
        f'<div class="readout" aria-live="polite" hidden><time></time>{"".join(readout)}</div></div>'
        f'<ul class="series-key">{"".join(labels)}</ul>'
    )


def _result_row(r: Dict[str, Any], has_prev: bool, target: int) -> str:
    cls = " class=\"p1-end\"" if r["rank"] == target else ""
    src = SOURCE_TEXT.get(r["label_source"], r["label_source"])
    reason = f"：{escape(r['reason'])}" if r["label_source"] == "rule" and r["reason"] else ""
    case = r.get("case")
    if case:
        reason += (f"<br><a href=\"{escape(r['case_url'])}\" target=\"_blank\" rel=\"noopener\">"
                   f"案件：{escape(STATUS_TEXT.get(case['status'], case['status']))}</a>")
    return (
        f"<tr{cls}><td class=\"num\">{r['rank']}</td><td class=\"num\">{_delta_html(r, has_prev)}</td>"
        f"<td><span class=\"chip {r['label']}\">{LABEL_TEXT[r['label']]}</span></td>"
        f"<td><a href=\"{escape(r['url'])}\" target=\"_blank\" rel=\"noopener\">{escape(r['title'])}</a>"
        f"<div class=\"url\">{escape(r['url'])}</div></td>"
        f"<td class=\"muted\">{src}{reason}</td></tr>"
    )


def _alerts_html(a: Dict[str, Any]) -> str:
    if a["alerts"]:
        items = []
        for al in a["alerts"]:
            _, word = LEVEL_META[al["level"]]
            link = (f"<a href=\"{escape(al['url'])}\" target=\"_blank\" rel=\"noopener\">{escape(al['title'])}</a>"
                    if al["url"] else escape(al["title"]))
            items.append(
                f"<li><span class=\"badge {al['level']}\">{word}</span>"
                f'<div><b>{escape(al["text"])}</b> <span class="muted">{escape(al["move"])}</span>'
                f'<div class="alert-sub">{link}</div></div></li>'
            )
        return f"<ul class=\"alerts\">{''.join(items)}</ul>"
    if a["has_prev"]:
        return f"<p class=\"empty\">與上次抓取相比，{escape(a['target_label'])}和特殊區塊都沒有重要變化。</p>"
    return "<p class=\"empty\">這是第一次抓取，下次抓取後才會比對變化。</p>"


def _blocks_html(a: Dict[str, Any]) -> str:
    rows = []
    for b in a["blocks"]:
        if b["block"] in ("related_searches", "autocomplete"):
            continue
        title = (f"<a href=\"{escape(b['url'])}\" target=\"_blank\" rel=\"noopener\">{escape(b['title'])}</a>"
                 if b["url"] else escape(b["title"]))
        sub = f"<div class=\"url\">{escape(b['snippet'] or b['url'])}</div>" if (b["snippet"] or b["url"]) else ""
        reason = f"：{escape(b['reason'])}" if b["label_source"] == "rule" and b["reason"] else ""
        case = b.get("case")
        if case:
            reason += (f"<br><a href=\"{escape(b['case_url'])}\" target=\"_blank\" rel=\"noopener\">"
                       f"案件：{escape(STATUS_TEXT.get(case['status'], case['status']))}</a>")
        rows.append(
            f"<tr><td>{escape(b['name'])}</td><td class=\"num\">{b['position']}</td>"
            f"<td><span class=\"chip {b['label']}\">{LABEL_TEXT[b['label']]}</span></td>"
            f"<td>{title}{sub}</td><td class=\"muted\">{SOURCE_TEXT.get(b['label_source'], '')}{reason}</td></tr>"
        )
    if not rows:
        return "<p class=\"empty\">這次抓取沒有熱門新聞、影片、論壇、精選摘要等特殊區塊。</p>"
    return ("<div class=\"table-wrap\"><table class=\"block-list\"><thead><tr><th>區塊</th><th>位置</th><th>判定</th><th>內容</th><th>判定來源</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>")


def _terms_html(a: Dict[str, Any]) -> str:
    groups = []

    def group(title: str, terms) -> None:
        chips = "".join(
            f'<span class="chip {label}">{"▲ " if label == "negative" else ""}{escape(text)}</span>'
            for label, text in terms
        )
        groups.append(f'<div><h4>{title}</h4><div class="suggestions">{chips or "無資料"}</div></div>')

    for block, name in (("autocomplete", "搜尋建議"), ("related_searches", "相關搜尋")):
        group(name, ((b["label"], b["title"]) for b in a["blocks"] if b["block"] == block))
    if a["suggestions"]:
        group("建議加入監控的關鍵字", ((s["label"], s["text"]) for s in a["suggestions"]))
    return '<div class="term-groups">' + "".join(groups) + "</div>"


def _section(title: str, symbol: str, content: str, hint: str = "") -> str:
    note = f'<span class="muted">{escape(hint)}</span>' if hint else ""
    return (
        f'<section class="card report-box"><header><h3>{icon(symbol)}{escape(title)}</h3>{note}</header>'
        f'{content}</section>'
    )


def _metrics(items) -> str:
    cells = "".join(
        f'<div><dt>{icon(symbol, 16)}{escape(label)}</dt><dd class="{tone}">{value}</dd></div>'
        for symbol, label, value, tone in items
    )
    return f'<dl class="card report-metrics">{cells}</dl>'


def _keyword_section(a: Dict[str, Any], idx: int) -> str:
    s, tl, target, depth = a["stats"], a["target_label"], a["target"], a["depth"]
    first_neg = f"#{s['first_negative']}" if s["first_negative"] else "無"
    metrics = _metrics([
        ("flag", f"{tl}負面結果", s["neg_in_target"], "risk" if s["neg_in_target"] else ""),
        ("check", f"{tl}可控＋正面", f'{s["ctrl_in_target"]}<small> / {target}</small>', "controlled"),
        ("chart", "最高負面排名", f'{first_neg}<small> 共 {s["negatives_total"]} 筆</small>', ""),
        ("layers", "區塊與建議負面", s["neg_blocks"], ""),
        ("list", "待人工確認", s["unreviewed"], ""),
    ])
    if a["opportunities"]:
        rows = "".join(
            f'<tr><td class="num">{r["rank"]}</td><td><span class="chip {r["label"]}">{LABEL_TEXT[r["label"]]}</span></td>'
            f'<td><a href="{escape(r["url"])}" target="_blank" rel="noopener">{escape(r["title"])}</a>'
            f'<div class="url">{escape(r["url"])}</div></td><td class="num">{r["rank"] - target}</td></tr>'
            for r in a["opportunities"]
        )
        opp = (f'<div class="table-wrap"><table class="opportunities"><thead><tr><th>排名</th><th>類型</th><th>頁面</th>'
               f'<th>距{escape(tl)}</th></tr></thead><tbody>{rows}</tbody></table></div>')
    else:
        message = (f"第 {target + 1}–{depth} 名沒有可控或正面結果。" if target < depth
                   else "監控範圍與目標範圍相同，沒有額外排名可供分析。")
        opp = f'<p class="empty">{message}</p>'

    shown = max(target + FULL_TABLE_EXTRA, 30)
    header = "<thead><tr><th>排名</th><th>變化</th><th>判定</th><th>頁面</th><th>判定來源</th></tr></thead>"

    def rankings(items) -> str:
        rows = "".join(_result_row(r, a["has_prev"], target) for r in items)
        return f'<div class="table-wrap"><table class="ranking">{header}<tbody>{rows}</tbody></table></div>'

    ranking = rankings(a["results"][:shown]) if a["results"] else '<p class="empty">沒有自然搜尋結果。</p>'
    rest = a["results"][shown:]
    if rest:
        rest_neg = sum(1 for r in rest if r["label"] == "negative")
        ranking += (f'<details class="rest"><summary>顯示第 {shown + 1}–{a["results"][-1]["rank"]} 名'
                    f'（其中負面 {rest_neg} 筆）</summary>{rankings(rest)}</details>')
    feats = "、".join(FEATURE_TEXT.get(f, f) for f in a["features"]) or "無"
    when = a["fetched_at"].replace("T", " ")[:16]
    return (
        f'<article id="kw{idx}" class="report-panel"><div class="report-context">'
        f'<h2>{escape(a["keyword"])}</h2><span>{icon("clock", 15)}最近抓取 {escape(when)}</span>'
        f'<span>來源 {escape(a["provider"])}</span><span>監控前 {depth} 名</span><span>壓制目標 {escape(tl)}</span></div>'
        f'{metrics}<div class="report-split">'
        + _section("負面結果排名走勢", "chart", _chart(a), f"最近 {len(a['history'])} 次抓取 · 越上方排名越前")
        + _section("變化提醒", "alert", _alerts_html(a), f"{len(a['alerts'])} 則")
        + '</div>'
        + _section("特殊區塊", "layers", _blocks_html(a), feats)
        + _section("搜尋建議與相關搜尋", "search", _terms_html(a), "▲ 為負面詞")
        + _section(f"可推進{tl}的機會", "target", opp, "目標範圍外的可控與正面頁面")
        + _section("完整排名", "list", ranking, f"共 {len(a['results'])} 筆自然結果")
        + '</article>'
    )


def _title(text: str) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    return (f'<div class="page-heading"><h1>{escape(text)}</h1>'
            f'<span class="muted report-time">{icon("clock", 15)}報告產生時間 {now}</span></div>')


def _pending_count(client: Dict[str, Any], analyses: List[Dict[str, Any]]) -> int:
    return len(set(active_keywords(client)) - {a["keyword"] for a in analyses})


def write_client_report(client: Dict[str, Any], analyses: List[Dict[str, Any]], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    pending = _pending_count(client, analyses)
    nav = "".join(f'<a href="#kw{i}">{escape(a["keyword"])}</a>' for i, a in enumerate(analyses))
    sections = "".join(_keyword_section(a, i) for i, a in enumerate(analyses))
    if pending:
        note = f'<p class="card muted">{pending} 個關鍵字待首次抓取，取得資料後才會列入排名統計。</p>'
    else:
        note = "" if sections else '<p class="card muted">目前沒有監控中的關鍵字。</p>'
    body = (
        f'<a class="report-back" href="index.html">{icon("arrow-left", 16)}所有客戶</a>'
        + _title(f"{client['name']} · 搜尋結果監控")
        + note
        + (f'<nav class="report-tabs" aria-label="監控關鍵字">{nav}</nav>' if nav else "")
        + sections
    )
    path = out_dir / f"{client['id']}.html"
    path.write_text(_page(f"{client['name']} 監控報告", body, with_js=True), encoding="utf-8")
    return path


def _sparkline(a: Dict[str, Any]) -> str:
    values = [h["neg_in_target"] for h in a["history"]]
    if len(values) < 2:
        return ""
    lo, span = min(values), max(1, max(values) - min(values))
    points = " ".join(f"{i * 74 / (len(values) - 1):.1f},{21 - (v - lo) * 15 / span:.1f}" for i, v in enumerate(values))
    return (f'<svg class="spark" viewBox="0 0 74 26" role="img" aria-label="最近 {len(values)} 次負面筆數走勢">'
            f'<title>負面筆數 {"、".join(map(str, values))}</title>'
            f'<polygon points="0,26 {points} 74,26" fill="currentColor" opacity=".08"/>'
            f'<polyline points="{points}" stroke="currentColor" fill="none" stroke-width="1.7" stroke-linejoin="round"/></svg>')


def write_index(entries: List[Dict[str, Any]], out_dir: Path, tl: str = "第一頁") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, priority, pending = [], [], []
    affected = 0
    headers = ["客戶", "關鍵字", tl + "負面", tl + "可控＋正面", "最高負面", "區塊／建議負面", "需處理提醒", "最近抓取"]
    for e in entries:
        name = escape(e["client"]["name"])
        count = _pending_count(e["client"], e["analyses"])
        if count:
            pending.append(f'<span class="chip">{name} · {count} 個關鍵字</span>')
        for idx, a in enumerate(e["analyses"]):
            s, kw = a["stats"], escape(a["keyword"])
            url = f'{escape(e["client"]["id"])}.html#kw{idx}'
            alerts = [al for al in a["alerts"] if al["level"] in ("critical", "serious")]
            affected += bool(s["neg_in_target"])
            for al in alerts:
                level = al["level"]
                item = (
                    f'<li><span class="badge {level}">{LEVEL_META[level][1]}</span>'
                    f'<div><a href="{url}">{escape(al["title"])}</a>'
                    f'<div class="alert-sub">{name} · {kw}</div></div>'
                    f'<div class="alert-move">{escape(al["text"])}<span>{escape(al["move"])}</span></div></li>'
                )
                priority.append((level, item))
            cells = [
                f'<a href="{url}">{name}</a>',
                f'<a href="{url}">{kw}{icon("chevron", 14)}</a>',
                f'<span class="report-neg">{s["neg_in_target"]}{_sparkline(a)}</span>',
                f'{s["ctrl_in_target"]}<span class="muted"> / {a["target"]}</span>',
                f'#{s["first_negative"]}' if s["first_negative"] else "無",
                str(s["neg_blocks"]),
                f'<span class="badge critical">{len(alerts)} 則</span>' if alerts else "—",
                escape(a["fetched_at"][:16].replace("T", " ")),
            ]
            rows.append("<tr>" + "".join(f'<td data-label="{escape(h)}">{v}</td>' for h, v in zip(headers, cells)) + "</tr>")
    body = _title("搜尋結果監控總覽")
    if rows:
        body += _metrics([
            ("clients", "有資料的客戶", sum(bool(e["analyses"]) for e in entries), ""),
            ("search", "有資料的關鍵字", len(rows), "controlled"),
            ("flag", f"{tl}有負面的關鍵字", affected, ""),
            ("alert", "需處理提醒", len(priority), "risk" if priority else ""),
        ])
        table = ('<div class="table-wrap"><table class="idx"><thead><tr>'
                 + "".join(f'<th>{escape(h)}</th>' for h in headers)
                 + f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')
        body += _section("關鍵字監控", "chart", table, "選擇關鍵字查看詳細報告")
        if priority:
            items = "".join(item for _, item in sorted(priority, key=lambda p: p[0]))
            body += _section("需處理提醒", "alert", f'<ul class="alerts priority">{items}</ul>', "依緊急程度排序")
    if pending:
        body += _section("待首次抓取", "clock", f'<div class="suggestions">{"".join(pending)}</div>',
                         "取得資料後才會列入排名統計")
    elif not rows:
        body += '<p class="card muted">目前沒有監控中的關鍵字。</p>'
    path = out_dir / "index.html"
    path.write_text(_page("搜尋結果監控總覽", body), encoding="utf-8")
    return path


def generate_reports(cfg: Config, store: Store, client_id: Optional[str] = None) -> Path:
    """使用現有快照更新總覽與指定客戶的明細，未指定時更新全部明細。"""
    out_dir = cfg.resolve(cfg.settings["report_dir"])
    cases = Cases(store)
    port = int(cfg.settings.get("workbench_port", 8765))
    entries = []
    for client in cfg.clients:
        analyses = analyze_client(store, cfg, client)
        entries.append({"client": client, "analyses": analyses})
        if client_id and client["id"] != client_id:
            continue
        by_key = cases.by_key(client["id"])
        for a in analyses:
            for r in a["results"] + [b for b in a["blocks"] if b["url_key"]]:
                c = by_key.get(r.get("url_key") or r["key"])
                if c:
                    r["case"] = c
                    r["case_url"] = f"http://127.0.0.1:{port}/case/{c['id']}"
        write_client_report(client, analyses, out_dir)
    index = write_index(entries, out_dir, cfg.target_label)
    return out_dir / f"{client_id}.html" if client_id else index
