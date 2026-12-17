from __future__ import annotations

from typing import Any, Dict, List, Optional

from .classify import classify_block, classify, normalize_url
from .config import Config, active_keywords
from .providers import BLOCK_NAMES, TEXT_BLOCKS
from .store import Store

CONTROLLED = ("owned", "positive")
LEVEL_ORDER = {"critical": 0, "serious": 1, "warning": 2, "good": 3}
RISE = 2        # 目標範圍內上升幾名以上就提醒
FAST_RISE = 5   # 目標範圍外一次上升幾名以上就提前預警


def classified_results(store: Store, cfg: Config, client: Dict[str, Any], run_id: int) -> List[Dict[str, Any]]:
    rows = store.results(run_id)
    for r in rows:
        r["label"], r["label_source"], r["reason"] = classify(r, client, cfg)
        r["key"] = normalize_url(r["url"])
    return rows


_classified = classified_results  # 舊名稱


def classified_blocks(store: Store, cfg: Config, client: Dict[str, Any], run_id: int) -> List[Dict[str, Any]]:
    rows = store.blocks(run_id)
    for b in rows:
        b["label"], b["label_source"], b["reason"] = classify_block(b, client, cfg)
        b["name"] = BLOCK_NAMES.get(b["block"], b["block"])
        b["url_key"] = normalize_url(b["url"]) if b["url"] else ""
        b["key"] = b["block"] + "|" + (b["url_key"] or b["title"].strip().lower())
    return rows


def _move(prev_rank: Optional[int], now: Optional[int], depth: int, has_prev: bool = True) -> str:
    before = f"#{prev_rank}" if prev_rank else ("新出現" if has_prev else "—")
    after = f"#{now}" if now else f"{depth} 名外"
    return f"{before} → {after}"


def _alert(level: str, text: str, item: Dict[str, Any], move: str, rank: Optional[int] = None) -> Dict[str, Any]:
    return {"level": level, "text": text, "title": item["title"], "url": item.get("url", ""), "move": move, "rank": rank}


def analyze_keyword(store: Store, cfg: Config, client: Dict[str, Any], keyword: str) -> Optional[Dict[str, Any]]:
    target, depth, tl = cfg.target, cfg.depth, cfg.target_label
    runs = store.runs(client["id"], keyword, int(cfg.settings["history_runs"]))
    if not runs:
        return None
    snapshots = [(run, classified_results(store, cfg, client, run["id"])) for run in runs]
    latest_run, current = snapshots[-1]
    prev_run, prev = snapshots[-2] if len(snapshots) > 1 else (None, None)
    prev_by_key = {r["key"]: r for r in prev} if prev else {}
    blocks = classified_blocks(store, cfg, client, latest_run["id"])
    prev_blocks = classified_blocks(store, cfg, client, prev_run["id"]) if prev_run else []

    for r in current:
        p = prev_by_key.get(r["key"])
        r["prev_rank"] = p["rank"] if p else None
        r["delta"] = (p["rank"] - r["rank"]) if p else None  # 正數 = 上升

    alerts: List[Dict[str, Any]] = []
    if prev is not None:
        cur_by_key = {r["key"]: r for r in current}
        for r in current:
            if r["label"] != "negative":
                continue
            pr = r["prev_rank"]
            mv = _move(pr, r["rank"], depth)
            if r["rank"] <= target:
                if pr is None or pr > target:
                    alerts.append(_alert("critical", f"負面結果進入{tl}", r, mv, r["rank"]))
                elif pr - r["rank"] >= RISE:
                    alerts.append(_alert("serious", "負面結果排名上升", r, mv, r["rank"]))
            elif pr is None:
                alerts.append(_alert("warning", f"新的負面結果出現（尚未進入{tl}）", r, mv, r["rank"]))
            elif pr - r["rank"] >= FAST_RISE:
                alerts.append(_alert("warning", f"負面結果快速上升，接近{tl}", r, mv, r["rank"]))
        for p in prev:
            if p["rank"] > target:
                continue
            c = cur_by_key.get(p["key"])
            now = c["rank"] if c else None
            if now is not None and now <= target:
                continue
            label = c["label"] if c else p["label"]
            mv = _move(p["rank"], now, depth)
            if label == "negative":
                alerts.append(_alert("good", f"負面結果跌出{tl}", c or p, mv, now))
            elif label in CONTROLLED:
                alerts.append(_alert("warning", f"可控結果跌出{tl}", c or p, mv, now))

        prev_neg = {b["key"]: b for b in prev_blocks if b["label"] == "negative"}
        cur_neg = {b["key"]: b for b in blocks if b["label"] == "negative"}
        for key, b in cur_neg.items():
            if key not in prev_neg:
                alerts.append(_alert("serious", f"{b['name']}出現負面內容", b, b["name"]))
        for key, b in prev_neg.items():
            if key not in cur_neg:
                alerts.append(_alert("good", f"{b['name']}的負面內容已消失", b, b["name"]))

    alerts.sort(key=lambda a: (LEVEL_ORDER[a["level"]], a["rank"] or 999))

    in_target = [r for r in current if r["rank"] <= target]
    negatives = [r for r in current if r["label"] == "negative"]
    monitored = {k.lower() for k in active_keywords(client)} | {keyword.strip().lower()}
    suggestions: Dict[str, Dict[str, Any]] = {}
    for b in blocks:
        text = b["title"].strip()
        if b["block"] in TEXT_BLOCKS and text and text.lower() not in monitored and text.lower() not in suggestions:
            suggestions[text.lower()] = {"text": text, "label": b["label"], "source": b["name"]}

    history = []
    for i, (run, rows) in enumerate(snapshots):
        run_blocks = blocks if i == len(snapshots) - 1 else classified_blocks(store, cfg, client, run["id"])
        history.append({
            "date": run["fetched_at"][:10],
            "fetched_at": run["fetched_at"],
            "neg_in_target": sum(1 for r in rows if r["label"] == "negative" and r["rank"] <= target),
            "ctrl_in_target": sum(1 for r in rows if r["label"] in CONTROLLED and r["rank"] <= target),
            "neg_blocks": sum(1 for b in run_blocks if b["label"] == "negative"),
            "ranks": {r["key"]: r["rank"] for r in rows if r["label"] == "negative"},
        })

    return {
        "keyword": keyword,
        "target": target,
        "depth": depth,
        "target_label": tl,
        "fetched_at": latest_run["fetched_at"],
        "provider": latest_run["provider"],
        "features": latest_run["features"],
        "results": current,
        "blocks": blocks,
        "has_prev": prev is not None,
        "alerts": alerts,
        "stats": {
            "neg_in_target": sum(1 for r in in_target if r["label"] == "negative"),
            "ctrl_in_target": sum(1 for r in in_target if r["label"] in CONTROLLED),
            "first_negative": negatives[0]["rank"] if negatives else None,
            "negatives_total": len(negatives),
            "neg_blocks": sum(1 for b in blocks if b["label"] == "negative"),
            "unreviewed": sum(1 for r in current if r["label_source"] in ("rule", "default")),
        },
        "negatives": negatives,
        "opportunities": [r for r in current if r["label"] in CONTROLLED and r["rank"] > target],
        "suggestions": sorted(suggestions.values(), key=lambda s: (s["label"] != "negative", s["text"])),
        "history": history,
    }


def analyze_client(store: Store, cfg: Config, client: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for kw in active_keywords(client):
        a = analyze_keyword(store, cfg, client, kw)
        if a:
            out.append(a)
    return out
