"""以本機搜尋快照比較發布後的文章排名與同一關鍵字的負面結果。"""
from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Optional
from urllib.parse import urlencode

from .classify import classify, normalize_url
from .config import active_keywords


@dataclass
class _Observation:
    keyword: str
    checked: str = ""
    first: Optional[int] = None
    latest: Optional[int] = None
    repeated: bool = False
    negatives: str = "—"


def _observe(planner, client: dict, keyword: str, key: str, published: str) -> _Observation:
    # 以 runs 的客戶、關鍵字、時間索引只取三個時間點。與發布回執同秒的抓取不算發布後。
    def snapshot(before=False, earliest=False):
        op = "<" if before else ">"
        order = "ASC" if earliest else "DESC"
        return planner.conn.execute(
            "SELECT id, fetched_at FROM runs WHERE client_id=? AND keyword=? AND provider!='demo' "
            f"AND fetched_at {op} ? ORDER BY fetched_at {order}, id {order} LIMIT 1",
            (client["id"], keyword, published),
        ).fetchone()

    def rank(rows):
        return next((r["rank"] for r in rows if normalize_url(r["url"]) == key), None)

    def negatives(rows):
        return sum(classify(r, client, planner.cfg)[0] == "negative"
                   for r in rows if r["rank"] <= planner.cfg.target)

    obs = _Observation(keyword)
    first = snapshot(earliest=True)
    if first is None:
        return obs
    latest = snapshot()
    obs.checked = latest["fetched_at"]
    obs.repeated = first["id"] != latest["id"]
    rows = planner.store.results(latest["id"])
    obs.latest = rank(rows)
    obs.first = rank(planner.store.results(first["id"])) if obs.repeated else obs.latest
    previous = snapshot(before=True)
    baseline = negatives(planner.store.results(previous["id"])) if previous else "—"
    obs.negatives = f"{baseline} → {negatives(rows)}"
    return obs


def _change(obs: _Observation) -> tuple[str, str]:
    if not obs.checked:
        return "待首次抓取", ""
    if not obs.repeated:
        return "待下次抓取", ""
    if obs.first is None:
        return ("新上榜", "positive") if obs.latest is not None else ("未上榜", "")
    if obs.latest is None:
        return "跌出榜單", "negative"
    delta = obs.first - obs.latest
    if delta > 0:
        return f"上升 {delta} 名", "positive"
    if delta < 0:
        return f"下降 {-delta} 名", "negative"
    return "持平", ""


def _row(obs: _Observation) -> str:
    def position(value):
        if value is not None:
            return f"第 {value} 名"
        return "未上榜" if obs.checked else "—"

    change, tone = _change(obs)
    stamp = escape(obs.checked[:16].replace("T", " ")) or "—"
    return (
        f'<tr><th scope="row">{escape(obs.keyword)}</th>'
        f'<td data-label="首次排名">{position(obs.first)}</td>'
        f'<td data-label="最新排名"><strong>{position(obs.latest)}</strong></td>'
        f'<td data-label="排名變化"><span class="chip {tone}">{change}</span></td>'
        f'<td data-label="負面筆數">{obs.negatives}</td>'
        f'<td data-label="最近抓取">{stamp}</td></tr>'
    )


def render_effects(planner, task: dict, record: dict) -> str:
    """只讀取此客戶啟用中的關鍵字。檢視頁面不觸發搜尋或發文。"""
    if record.get("state") != "published" or not record.get("result_url") or not record.get("updated_at"):
        return ""
    client = planner.cfg.find(task["client_id"])
    if not client:
        return ""
    section = '<section id="effects" class="card effects" aria-labelledby="effects-title">'
    title = '<h2 id="effects-title">發布後成效</h2>'
    if task.get("status") == "dropped":
        return f"{section}{title}<p>這項任務已放棄，已停止追蹤排名。</p></section>"
    keywords = active_keywords(client)
    selected = (task.get("keyword") or "").strip()
    settings = escape("/clients?" + urlencode({"client": client["id"]}))
    if not keywords or (selected and selected not in keywords):
        message = f"「{escape(selected)}」未啟用監控。" if selected else "目前沒有啟用中的關鍵字。"
        return f'{section}{title}<p>{message}<a href="{settings}">管理關鍵字</a></p></section>'
    key = normalize_url(record["result_url"])
    observations = [_observe(planner, client, kw, key, record["updated_at"])
                    for kw in ([selected] if selected else keywords)]
    checked = sum(bool(o.checked) for o in observations)
    summary = f"已抓取 {checked} / {len(observations)} 個關鍵字"
    if checked:
        summary += f"，{sum(o.latest is not None for o in observations)} 個上榜"
    rows = "".join(_row(o) for o in observations)
    return (
        f'{section}<div class="effects-head">{title}'
        f'<span>{summary}</span>'
        f'<a href="{settings}">如何抓取排名？</a></div>'
        '<div class="effects-list" role="region" aria-label="各關鍵字的搜尋排名" tabindex="0">'
        '<table><thead><tr><th>關鍵字</th><th>首次排名</th><th>最新排名</th>'
        '<th>排名變化</th><th>負面筆數</th><th>最近抓取</th></tr></thead>'
        f'<tbody>{rows}</tbody></table></div>'
        '<p>排名比較發布後首次與最近一次抓取。未上榜表示抓取範圍內未出現文章網址。</p>'
        f'<p>負面筆數比較前 {planner.cfg.target} 名的自然搜尋結果（發布前最近一次 → 最新）。'
        '「—」代表缺少資料。整體變化可能受多種因素影響。</p></section>'
    )
