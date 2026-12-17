from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

from .providers import SerpPage

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL,
    keyword TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    provider TEXT NOT NULL,
    features TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_runs_lookup ON runs (client_id, keyword, fetched_at);
CREATE TABLE IF NOT EXISTS results (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    rank INTEGER NOT NULL,
    url TEXT NOT NULL,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    snippet TEXT NOT NULL,
    PRIMARY KEY (run_id, rank)
);
CREATE TABLE IF NOT EXISTS serp_blocks (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    block TEXT NOT NULL,
    position INTEGER NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    snippet TEXT NOT NULL DEFAULT '',
    rating REAL
);
CREATE INDEX IF NOT EXISTS idx_blocks_run ON serp_blocks (run_id);
CREATE TABLE IF NOT EXISTS builder_directory (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, domain TEXT NOT NULL UNIQUE, fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS builder_search (
    topic TEXT NOT NULL, domain TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
    score REAL, fetched_at TEXT NOT NULL, PRIMARY KEY (topic,domain)
);
CREATE TABLE IF NOT EXISTS builder_mentions (
    topic TEXT NOT NULL, domain TEXT NOT NULL, service TEXT NOT NULL,
    PRIMARY KEY (topic,domain,service),
    FOREIGN KEY (topic,domain) REFERENCES builder_search(topic,domain) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS builder_finds (
    topic TEXT NOT NULL, provider TEXT NOT NULL, domain TEXT NOT NULL, creation TEXT NOT NULL,
    public TEXT NOT NULL, hosting TEXT NOT NULL, entry_doc TEXT NOT NULL, entry TEXT NOT NULL,
    action TEXT NOT NULL, fetched_at TEXT NOT NULL, current INTEGER NOT NULL,
    PRIMARY KEY(topic,provider)
);
CREATE TABLE IF NOT EXISTS builder_scan_reports (
    topic TEXT PRIMARY KEY, requests INTEGER NOT NULL, partial INTEGER NOT NULL, reviewed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tag_guides (
    domain TEXT PRIMARY KEY, author_guide TEXT NOT NULL, public_guide TEXT NOT NULL,
    kind TEXT NOT NULL, fetched_at TEXT NOT NULL, current INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tag_catalogs (
    domain TEXT PRIMARY KEY, entry TEXT NOT NULL, title TEXT NOT NULL,
    kind TEXT NOT NULL, fetched_at TEXT NOT NULL, current INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS author_tag_editors (
    domain TEXT PRIMARY KEY, editor TEXT NOT NULL, author_guide TEXT NOT NULL,
    archive_guide TEXT NOT NULL, editor_guide TEXT NOT NULL,
    fetched_at TEXT NOT NULL, current INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sitewide_tags (
    domain TEXT PRIMARY KEY, author_guide TEXT NOT NULL, archive_guide TEXT NOT NULL,
    verified INTEGER NOT NULL, fetched_at TEXT NOT NULL, current INTEGER NOT NULL,
    workspace TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS builder_rounds (
    topic TEXT NOT NULL REFERENCES builder_scan_reports(topic) ON DELETE CASCADE,
    number INTEGER NOT NULL, planned INTEGER NOT NULL, position INTEGER NOT NULL,
    query TEXT NOT NULL, results INTEGER NOT NULL, added INTEGER NOT NULL,
    supplement INTEGER NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY (topic,number)
);
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # 工作台由請求處理器的鎖保護共用連線，允許在不同執行緒使用
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)

    def save_run(self, client_id: str, keyword: str, page: SerpPage, provider: str, fetched_at: str) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO runs (client_id, keyword, fetched_at, provider, features) VALUES (?,?,?,?,?)",
                (client_id, keyword, fetched_at, provider, json.dumps(page.features)),
            )
            run_id = cur.lastrowid
            self.conn.executemany(
                "INSERT INTO results (run_id, rank, url, domain, title, snippet) VALUES (?,?,?,?,?,?)",
                [
                    (run_id, r.rank, r.url, (urlparse(r.url).hostname or "").lower(), r.title, r.snippet)
                    for r in page.results
                ],
            )
            self.conn.executemany(
                "INSERT INTO serp_blocks (run_id, block, position, title, url, snippet, rating) VALUES (?,?,?,?,?,?,?)",
                [(run_id, b.block, b.position, b.title, b.url, b.snippet, b.rating) for b in page.blocks],
            )
        return run_id

    def runs(self, client_id: str, keyword: str, limit: int) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM runs WHERE client_id=? AND keyword=? ORDER BY fetched_at DESC, id DESC LIMIT ?",
            (client_id, keyword, limit),
        ).fetchall()
        out = [dict(r) for r in reversed(rows)]
        for r in out:
            r["features"] = json.loads(r["features"])
        return out

    def results(self, run_id: int) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT rank, url, domain, title, snippet FROM results WHERE run_id=? ORDER BY rank", (run_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def blocks(self, run_id: int) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT block, position, title, url, snippet, rating FROM serp_blocks WHERE run_id=? ORDER BY rowid",
            (run_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def keywords(self, client_id: str) -> List[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT keyword FROM runs WHERE client_id=? ORDER BY keyword", (client_id,)
        ).fetchall()
        return [r["keyword"] for r in rows]

    def delete_client(self, client_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM runs WHERE client_id=?", (client_id,))
