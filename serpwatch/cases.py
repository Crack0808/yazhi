"""負面結果處置案件：資料表、與監控資料同步、狀態追蹤。"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional

from .analyze import classified_blocks, classified_results
from .config import Config, active_keywords
from .store import Store

STATUSES = {
    "new": "待分流",
    "working": "處理中",
    "submitted": "已提交",
    "waiting": "等待回覆",
    "removed": "已移除",
    "rejected": "被拒絕",
    "suppress": "轉壓制",
    "closed": "結案",
}
OPEN_STATUSES = ("new", "working", "submitted", "waiting", "rejected", "suppress")

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL,
    key TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    snippet TEXT NOT NULL DEFAULT '',
    first_seen TEXT NOT NULL,
    best_rank INTEGER,
    latest_rank INTEGER,
    keywords TEXT NOT NULL DEFAULT '[]',
    in_serp INTEGER NOT NULL DEFAULT 1,
    blocks TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'new',
    triage TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    UNIQUE (client_id, key)
);
CREATE TABLE IF NOT EXISTS case_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS case_drafts (
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    route TEXT NOT NULL,
    body TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (case_id, route)
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Cases:
    def __init__(self, store: Store):
        self.conn = store.conn
        self.conn.executescript(SCHEMA)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(cases)")}
        if "blocks" not in cols:  # 舊資料庫升級
            with self.conn:
                self.conn.execute("ALTER TABLE cases ADD COLUMN blocks TEXT NOT NULL DEFAULT '[]'")

    # ---------------------------------------------------------------- 讀取
    def _row(self, r) -> Dict[str, Any]:
        d = dict(r)
        d["keywords"] = json.loads(d["keywords"])
        d["triage"] = json.loads(d["triage"])
        d["blocks"] = json.loads(d.get("blocks") or "[]")
        return d

    def list(self, client_id: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM cases WHERE 1=1", []
        if client_id:
            sql += " AND client_id=?"
            args.append(client_id)
        if status == "open":
            sql += f" AND status IN ({','.join('?' * len(OPEN_STATUSES))})"
            args.extend(OPEN_STATUSES)
        elif status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY in_serp DESC, COALESCE(latest_rank, 999), updated_at DESC"
        return [self._row(r) for r in self.conn.execute(sql, args).fetchall()]

    def get(self, case_id: int) -> Optional[Dict[str, Any]]:
        r = self.conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
        return self._row(r) if r else None

    def by_key(self, client_id: str) -> Dict[str, Dict[str, Any]]:
        return {c["key"]: c for c in self.list(client_id)}

    def events(self, case_id: int) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM case_events WHERE case_id=? ORDER BY at DESC, id DESC", (case_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def drafts(self, case_id: int) -> Dict[str, Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM case_drafts WHERE case_id=?", (case_id,)).fetchall()
        return {r["route"]: dict(r) for r in rows}

    def counts(self) -> Dict[str, Dict[str, int]]:
        out: Dict[str, Dict[str, int]] = {}
        for r in self.conn.execute("SELECT client_id, status, COUNT(*) n FROM cases GROUP BY client_id, status"):
            out.setdefault(r["client_id"], {})[r["status"]] = r["n"]
        return out

    # ---------------------------------------------------------------- 寫入
    def log(self, case_id: int, kind: str, text: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO case_events (case_id, at, kind, text) VALUES (?,?,?,?)", (case_id, _now(), kind, text)
            )
            self.conn.execute("UPDATE cases SET updated_at=? WHERE id=?", (_now(), case_id))

    def set_status(self, case_id: int, status: str, note: str = "") -> None:
        if status not in STATUSES:
            raise ValueError(status)
        case = self.get(case_id)
        if not case or case["status"] == status and not note:
            return
        with self.conn:
            self.conn.execute("UPDATE cases SET status=?, updated_at=? WHERE id=?", (status, _now(), case_id))
        text = f"狀態：{STATUSES[case['status']]} → {STATUSES[status]}"
        self.log(case_id, "status", text + (f"\n{note}" if note else ""))

    def save_triage(self, case_id: int, triage: Dict[str, Any]) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE cases SET triage=?, updated_at=? WHERE id=?",
                (json.dumps(triage, ensure_ascii=False), _now(), case_id),
            )
        self.log(case_id, "triage", "更新分流資料")
        case = self.get(case_id)
        if case and case["status"] == "new":
            self.set_status(case_id, "working")

    def save_draft(self, case_id: int, route: str, body: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO case_drafts (case_id, route, body, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT (case_id, route) DO UPDATE SET body=excluded.body, updated_at=excluded.updated_at",
                (case_id, route, body, _now()),
            )

    # ---------------------------------------------------------------- 同步
    def sync(self, store: Store, cfg: Config, client_id: Optional[str] = None) -> Dict[str, int]:
        """把每位客戶最新一次抓取中的負面結果（含熱門新聞、論壇等特殊區塊）建成案件，並更新既有案件。"""
        stats = {"created": 0, "updated": 0, "left_serp": 0, "returned": 0}
        for client in cfg.select(client_id):
            seen: Dict[str, Dict[str, Any]] = {}

            def entry(key: str, url: str, title: str, snippet: str) -> Dict[str, Any]:
                return seen.setdefault(key, {"url": url, "title": title, "snippet": snippet, "rank": None,
                                             "keywords": [], "blocks": [], "negative": False})

            keywords = active_keywords(client)
            missing = set()
            for kw in keywords:
                runs = store.runs(client["id"], kw, 1)
                if not runs:
                    missing.add(kw)
                    continue
                run_id = runs[-1]["id"]
                for r in classified_results(store, cfg, client, run_id):
                    e = entry(r["key"], r["url"], r["title"], r["snippet"])
                    e["rank"] = r["rank"] if e["rank"] is None else min(e["rank"], r["rank"])
                    e["title"], e["snippet"] = r["title"], r["snippet"]
                    if kw not in e["keywords"]:
                        e["keywords"].append(kw)
                    e["negative"] = e["negative"] or r["label"] == "negative"
                for b in classified_blocks(store, cfg, client, run_id):
                    if not b["url_key"]:
                        continue
                    e = entry(b["url_key"], b["url"], b["title"], b["snippet"])
                    if kw not in e["keywords"]:
                        e["keywords"].append(kw)
                    if b["name"] not in e["blocks"]:
                        e["blocks"].append(b["name"])
                    e["negative"] = e["negative"] or b["label"] == "negative"

            existing = self.by_key(client["id"])
            now = _now()
            for key, r in seen.items():
                case = existing.get(key)
                kws = json.dumps(r["keywords"], ensure_ascii=False)
                blocks = json.dumps(r["blocks"], ensure_ascii=False)
                if case is None:
                    if not r["negative"]:
                        continue
                    with self.conn:
                        cur = self.conn.execute(
                            "INSERT INTO cases (client_id, key, url, title, snippet, first_seen, best_rank, latest_rank,"
                            " keywords, blocks, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (client["id"], key, r["url"], r["title"], r["snippet"], now, r["rank"], r["rank"],
                             kws, blocks, now),
                        )
                    where = f"#{r['rank']}" if r["rank"] else "、".join(r["blocks"])
                    self.log(cur.lastrowid, "system", f"由監控建立：{where}（{'、'.join(r['keywords'])}）")
                    stats["created"] += 1
                    continue
                ranks = [x for x in (case["best_rank"], r["rank"]) if x]
                with self.conn:
                    self.conn.execute(
                        "UPDATE cases SET title=?, snippet=?, latest_rank=?, best_rank=?, keywords=?, blocks=?, in_serp=1"
                        " WHERE id=?",
                        (r["title"], r["snippet"], r["rank"], min(ranks) if ranks else None, kws, blocks, case["id"]),
                    )
                stats["updated"] += 1
                if not case["in_serp"]:
                    where = f"#{r['rank']}" if r["rank"] else "、".join(r["blocks"])
                    self.log(case["id"], "system", f"重新出現在搜尋結果：{where}")
                    stats["returned"] += 1
            for key, case in existing.items():
                if key in seen:
                    continue
                remaining = [kw for kw in case["keywords"] if kw in keywords]
                # 沒有快照不能判定離榜，例如監控資料已清除但案件還在。
                awaiting_data = bool(case["in_serp"] and missing.intersection(remaining))
                leaving = case["in_serp"] and not awaiting_data
                if not leaving and remaining == case["keywords"]:
                    continue
                with self.conn:
                    self.conn.execute(
                        "UPDATE cases SET in_serp=?, latest_rank=NULL, blocks='[]', keywords=? WHERE id=?",
                        (int(awaiting_data), json.dumps(remaining, ensure_ascii=False), case["id"]),
                    )
                if not remaining:
                    self.log(case["id"], "system", f"已停止監控相關關鍵字：{'、'.join(case['keywords'])}。保留案件與歷史紀錄。")
                elif leaving:
                    self.log(case["id"], "system",
                             f"已不在任何監控關鍵字的前 {cfg.depth} 名，也不在特殊區塊。請用 site: 搜尋確認是否已從 Google 移除。")
                if leaving:
                    stats["left_serp"] += 1
        return stats


def check_url(url: str) -> str:
    """檢查原網頁目前狀態，回傳一行說明。"""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (serpwatch page check)"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            final = resp.geturl()
            moved = f"，已轉址到 {final}" if final.rstrip("/") != url.rstrip("/") else ""
            return f"HTTP {resp.status}：網頁仍可開啟{moved}"
    except urllib.error.HTTPError as e:
        hint = "：原網頁已刪除，可走「Google 移除過時內容」" if e.code in (404, 410) else ""
        return f"HTTP {e.code}{hint}"
    except Exception as e:  # 連線失敗、逾時等
        return f"無法連線：{e.__class__.__name__} {e}"
