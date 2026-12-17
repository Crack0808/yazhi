"""依客戶追蹤網域。工作台和命令列共用 SQLite 租約，查詢期間不佔用工作台鎖。"""
from __future__ import annotations

import re
import secrets
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from threading import RLock, Thread

from . import domain_feed, domain_scan

SUFFIXES = {"priority": ".com、.tw、.com.tw", "com": ".com", "tw": ".tw（含 .com.tw）", "com.tw": ".com.tw"}
LIMIT = 100
FEED_LIMIT = 20
DAY = 86400
LEASE = 300
SCHEMA = """
CREATE TABLE IF NOT EXISTS domain_jobs(
 client_id TEXT PRIMARY KEY, daily INTEGER DEFAULT 0, feed INTEGER DEFAULT 0,
 suffix TEXT DEFAULT 'priority', terms TEXT DEFAULT '', next_run INTEGER DEFAULT 0,
 token TEXT DEFAULT '', heartbeat INTEGER DEFAULT 0, message TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS domain_watch(
 client_id TEXT NOT NULL, domain TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 1,
 auction_at INTEGER DEFAULT 0, status TEXT DEFAULT 'waiting', expires_at TEXT DEFAULT '',
 detail TEXT DEFAULT '', checked INTEGER DEFAULT 0, PRIMARY KEY(client_id,domain)
);
"""


def stamp(epoch):
    return datetime.fromtimestamp(epoch).strftime("%m/%d %H:%M") if epoch else "—"


def filters(terms, suffix):
    parts = list(dict.fromkeys(re.findall(r"[^,，、\s]+", terms.lower())))
    if suffix not in SUFFIXES or len(parts) > 10 or any(not re.fullmatch("[a-z0-9-]{1,63}", p) for p in parts):
        raise ValueError("請選擇網域後綴，最多輸入 10 組英數或連字號片段。")
    return parts


def watch_names(text, variants=False):
    """依指定名稱建立固定追蹤清單。衍生的網域不會被標示為拍賣或已到期。"""
    if not variants:
        return domain_scan.parse_domains(text)
    stems = filters(text, "priority")
    if any(s.startswith("-") or s.endswith("-") for s in stems):
        raise ValueError("名稱的開頭和結尾不得為連字號。")
    return [domain_scan.normalize_domain(stem + suffix)
            for stem in stems for suffix in (".com", ".tw", ".com.tw")]


class Watch:
    def __init__(self, store, lock=None):
        self.conn = store.conn
        self.lock = lock or RLock()
        self.conn.executescript(SCHEMA)

    def job(self, cid):
        row = self.conn.execute("SELECT * FROM domain_jobs WHERE client_id=?", (cid,)).fetchone()
        job = dict(row) if row else dict(feed=0, daily=0, suffix="priority", terms="", next_run=0, message="", token="")
        job["busy"] = bool(job["token"] and job["heartbeat"] > time.time() - LEASE)
        if job["token"] and not job["busy"]:
            job["message"] = "上次掃描中斷，請重新掃描。"
        return job

    def rows(self, cid):
        return [dict(r) for r in self.conn.execute(
            """SELECT * FROM domain_watch WHERE client_id=?
               ORDER BY CASE status WHEN 'pending_delete' THEN 0 WHEN 'redemption' THEN 1
               WHEN 'expired' THEN 2 WHEN 'not_found' THEN 3 ELSE 4 END, pinned DESC, domain""", (cid,))]

    def _pin(self, cid, names):
        self.conn.executemany("""INSERT INTO domain_watch(client_id,domain) VALUES (?,?)
             ON CONFLICT(client_id,domain) DO UPDATE SET pinned=1""", [(cid, name) for name in names])
        count = self.conn.execute("SELECT count(*) FROM domain_watch WHERE client_id=? AND pinned=1", (cid,)).fetchone()[0]
        if count > LIMIT:
            raise ValueError(f"每位客戶可追蹤 {LIMIT} 個指定網域，請先移除部分項目。")

    def change(self, cid, action, domain=""):
        with self.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            if action == "stop":
                self.conn.execute("UPDATE domain_jobs SET daily=0,next_run=0 WHERE client_id=?", (cid,))
                return "已停用每日掃描。"
            if self.job(cid)["busy"]:
                raise ValueError("掃描進行中，請稍後再試。")
            name = domain_scan.normalize_domain(domain)
            if action == "pin":
                self._pin(cid, [name])
                return "已加入固定追蹤。"
            if action == "remove":
                self.conn.execute("DELETE FROM domain_watch WHERE client_id=? AND domain=?", (cid, name))
                return "已移除追蹤。若再次符合拍賣條件，仍會出現在候選清單。"
            raise ValueError("不支援的操作。")

    def start(self, cid, *, names=None, settings=None, due=False, background=True):
        """names 僅掃指定清單，不變更排程。settings 才會替換下次的搜尋條件。"""
        token = secrets.token_hex(16)
        now = int(time.time())
        with self.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            job = self.job(cid)
            if due and (not job["daily"] or job["next_run"] > now or job["busy"]):
                return
            if job["busy"]:
                raise ValueError("本客戶正在掃描，請等本次完成。")
            self.conn.execute("INSERT OR IGNORE INTO domain_jobs(client_id) VALUES (?)", (cid,))
            if settings is not None:
                suffix = settings["suffix"]
                terms = filters(settings["terms"], suffix)
                self.conn.execute("UPDATE domain_jobs SET suffix=?,terms=?,feed=?,daily=? WHERE client_id=?",
                                  (suffix, " ".join(terms), int(settings["feed"]), int(settings["daily"]), cid))
                job = self.job(cid)
            if names is not None:
                if not names:
                    raise ValueError("請先貼上要追蹤的網域。")
                names = list(dict.fromkeys(domain_scan.normalize_domain(n) for n in names))
                self._pin(cid, names)
            feed = bool(job["feed"] and names is None)
            targets = names if names is not None else [r["domain"] for r in self.rows(cid) if r["pinned"]]
            if not targets and not feed and not due:
                raise ValueError("請先加入指定網域，或選擇搜尋到期拍賣。")
            self.conn.execute("UPDATE domain_jobs SET token=?, heartbeat=?, message=? WHERE client_id=?",
                              (token, now, "正在讀取拍賣清單…" if feed else "準備查詢註冊狀態…", cid))
        args = (cid, token, job, targets, feed, names is None)
        if background:
            Thread(target=self._run, args=args, daemon=True).start()
        else:
            self._run(*args)
        return "已啟動背景掃描。"

    def _run(self, cid, token, job, targets, feed, full):
        def progress(message):
            return self.conn.execute("UPDATE domain_jobs SET message=?,heartbeat=? WHERE client_id=? AND token=?",
                                     (message, int(time.time()), cid, token)).rowcount

        note = ""
        failures = 0
        done = 0
        try:
            if feed:
                try:
                    hits = domain_feed.discover(job["terms"].split(), job["suffix"], FEED_LIMIT)
                except (OSError, ValueError):
                    note = "無法取得拍賣清單，保留上次候選。"
                else:
                    note = f"本次拍賣候選 {len(hits)} 筆。"
                    with self.lock, self.conn:
                        if not progress(note):
                            return
                        self.conn.execute("DELETE FROM domain_watch WHERE client_id=? AND pinned=0", (cid,))
                        self.conn.execute("UPDATE domain_watch SET auction_at=0 WHERE client_id=?", (cid,))
                        self.conn.executemany("""INSERT INTO domain_watch(client_id,domain,pinned,auction_at)
                            VALUES (?,?,0,?) ON CONFLICT(client_id,domain) DO UPDATE SET auction_at=excluded.auction_at""",
                            [(cid, name, int(time.time())) for name in hits])
                    targets = list(dict.fromkeys(targets + hits))
            for index, name in enumerate(targets):
                if index:
                    time.sleep(1.2)
                with self.lock, self.conn:
                    if not progress(f"{note} 正在查詢 {index+1} / {len(targets)} · {name}"):
                        return
                result = domain_scan.check_domain(name)
                with self.lock, self.conn:
                    if not progress(f"已查詢 {index+1} / {len(targets)}"):
                        return
                    self.conn.execute("""UPDATE domain_watch SET status=?,expires_at=?,detail=?,checked=?
                                      WHERE client_id=? AND domain=?""",
                                      (result["status"], result["expires_at"], result["detail"], int(time.time()), cid, name))
                done += 1
                if result["status"] in ("error", "unsupported", "rate_limited"):
                    failures += 1
                if result["status"] == "rate_limited":
                    note += "註冊局限制查詢，已停止本次掃描，請稍後再試。"
                    break
        except Exception:
            note += "掃描中斷，請稍後重試。"
        finally:
            now = int(time.time())
            with self.lock, self.conn:
                self.conn.execute("""UPDATE domain_jobs SET token='', heartbeat=?, message=?,
                    next_run=CASE WHEN daily=0 THEN 0 WHEN ? THEN ? ELSE next_run END WHERE client_id=? AND token=?""",
                    (now, f"{stamp(now)} · 已查詢 {done} / {len(targets)}，無法確認 {failures} 筆。{note}",
                     full, now+DAY, cid, token))

    def tick(self, clients):
        with self.lock:
            # 一次只排一位客戶，避免工作台重新開啟時同時下載多份大型拍賣清單。
            active = {c["id"] for c in clients}
            now = int(time.time())
            jobs = self.conn.execute(
                "SELECT client_id,token,heartbeat FROM domain_jobs WHERE daily=1 AND next_run<=? ORDER BY next_run",
                (now,)).fetchall()
            eligible = [j for j in jobs if j["client_id"] in active]
            if not eligible or any(j["token"] and j["heartbeat"] > now-LEASE for j in eligible):
                return
            self.start(eligible[0]["client_id"], due=True)


def command(cfg, args):
    from .store import Store
    cid = cfg.client(args.client)["id"]
    store = Store(cfg.resolve(cfg.settings["db"]))
    try:
        watch = Watch(store)
        names = None
        settings = None
        if args.file:
            names = domain_scan.parse_domains(Path(args.file).read_text(encoding="utf-8-sig"))
        elif args.discover:
            settings = dict(terms=args.terms, suffix=args.suffix, feed=True, daily=watch.job(cid)["daily"])
        watch.start(cid, names=names, settings=settings, background=False)
        print(watch.job(cid)["message"])
        for row in watch.rows(cid):
            print(row["domain"], row["status"], row["expires_at"] or "—", row["detail"], sep="\t")
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise SystemExit(str(exc)) from exc
    finally:
        store.conn.close()
