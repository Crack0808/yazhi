"""Majestic Million 公開榜單的本機索引，按原網域精確查詢。

來源 https://majestic.com/reports/majestic-million （CC BY 3.0）
僅保留網域、全球名次與引用子網數，與個別頁面的搜尋名次分開。
"""
import csv
import http.client
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path


_COUNT = 1_000_000
_MAX_BYTES = 110 * 1024 * 1024
_HOST = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")


def _cache(cfg):
    db = cfg.resolve(cfg.settings["db"])
    return db.with_name(db.name + ".majestic-million.sqlite3")


def _lines(response, deadline):
    size = int(response.getheader("Content-Length") or "0")
    if not 0 < size <= _MAX_BYTES:
        raise ValueError
    while size:
        raw = response.readline(2049)
        if not raw or len(raw) > min(size, 2048) or time.monotonic() > deadline:
            raise ValueError
        size -= len(raw)
        yield raw.decode("utf-8")


def _rows():
    deadline = time.monotonic() + 120
    with closing(http.client.HTTPSConnection("downloads.majestic.com", timeout=20)) as conn:
        conn.request("GET", "/majestic_million.csv", headers={"User-Agent": "SerpWatch/1.0", "Accept": "text/csv"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError
            rows = csv.reader(_lines(response, deadline), strict=True)
            header = next(rows, [])
            if header[:5] != ["GlobalRank", "TldRank", "Domain", "TLD", "RefSubNets"]:
                raise ValueError
            # 整份榜單應為一百萬筆連續名次，引用子網數遞減或持平。
            previous = 2 ** 32
            for rank in range(1, _COUNT + 1):
                row = next(rows, [])
                if len(row) != len(header) or row[0] != str(rank) or not row[4].isascii() or not row[4].isdigit():
                    raise ValueError
                name, subnets = row[2].lower(), int(row[4])
                if len(name) > 253 or not _HOST.fullmatch(name) or not 0 < subnets <= previous:
                    raise ValueError
                previous = subnets
                yield name, rank, subnets
            if next(rows, None) is not None:
                raise ValueError


def update(cfg):
    """僅連到固定的公開下載站。整份索引驗證完成後才取代舊檔。"""
    target = _cache(cfg)
    tmp = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".majestic-", delete=False) as f:
            tmp = Path(f.name)
        with closing(sqlite3.connect(tmp)) as db, db:
            db.execute("PRAGMA cache_size=-49152")
            db.execute("CREATE TABLE domains(domain TEXT PRIMARY KEY, rank INTEGER, subnets INTEGER) WITHOUT ROWID")
            with closing(_rows()) as rows:
                db.executemany("INSERT INTO domains VALUES(?,?,?)", rows)
            stamp = datetime.now().isoformat(timespec="seconds")
            db.execute("CREATE TABLE metadata(updated TEXT NOT NULL)")
            db.execute("INSERT INTO metadata VALUES(?)", (stamp,))
        os.replace(tmp, target)
        return stamp
    except (OSError, http.client.HTTPException, sqlite3.Error, csv.Error, ValueError):
        raise ValueError("無法更新 Majestic Million，請檢查網路或磁碟空間。原有榜單已保留。") from None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def lookup(cfg, domains):
    """唯讀且不連網。只查詢指定的網域，未上榜的主機不沿用上層網域資料。"""
    target = _cache(cfg)
    empty = {"updated": "", "ranks": {}}
    try:
        if target.is_symlink() or not target.is_file():
            return empty
        # 更新時只替換整個檔案，已開啟的讀取者仍可讀完原有版本。
        uri = target.absolute().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            stamp = db.execute("SELECT updated FROM metadata").fetchone()
            if not stamp or not isinstance(stamp[0], str):
                return empty
            datetime.fromisoformat(stamp[0])
            ranks = {}
            for domain in {s.lower() for s in domains if isinstance(s, str)}:
                row = db.execute("SELECT rank,subnets FROM domains WHERE domain=?", (domain,)).fetchone()
                if row and all(isinstance(n, int) and n > 0 for n in row) and row[0] <= _COUNT:
                    ranks[domain] = {"rank": row[0], "subnets": row[1]}
            return {"updated": stamp[0], "ranks": ranks}
    except (OSError, sqlite3.Error, ValueError):
        return empty
