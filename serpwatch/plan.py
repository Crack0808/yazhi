"""壓制規劃：算出每個關鍵字要擠掉幾個負面位置、可用的候選頁面、平台覆蓋缺口，並追蹤壓制任務。"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional

from .analyze import CONTROLLED, analyze_client
from .cases import Cases
from .classify import host_matches, matches_owned, normalize_url
from .config import Config, active_keywords
from .direct import BROWSER_AUTO, GrantStore
from .media_platforms import browser_permitted
from .publish_settings import get_channel
from .store import Store

# (id, 名稱, 網域, 排上品牌詞的速度, 投入成本, 說明)
PLATFORMS: List[Dict[str, Any]] = [
    {"id": "youtube", "name": "YouTube 頻道／影片", "domains": ["youtube.com"], "speed": "快", "effort": "中",
     "note": "頻道名和影片標題放品牌名；影片也可能出現在影片區塊，多佔一塊版面。"},
    {"id": "facebook", "name": "Facebook 粉絲專頁", "domains": ["facebook.com"], "speed": "快", "effort": "低",
     "note": "粉專名稱用品牌全名，定期發文維持活躍。"},
    {"id": "linkedin", "name": "LinkedIn 公司頁", "domains": ["linkedin.com"], "speed": "快", "effort": "低",
     "note": "B2B 品牌在品牌詞上通常排得很前面。"},
    {"id": "104", "name": "104 人力銀行公司頁", "domains": ["104.com.tw"], "speed": "快", "effort": "低",
     "note": "台灣品牌詞常見的高排名頁面，完整填寫公司介紹。"},
    {"id": "instagram", "name": "Instagram", "domains": ["instagram.com"], "speed": "中", "effort": "低",
     "note": "消費品牌適用。"},
    {"id": "threads", "name": "Threads", "domains": ["threads.net", "threads.com"], "speed": "中", "effort": "低",
     "note": "帳號名稱用品牌名。"},
    {"id": "x", "name": "X（Twitter）", "domains": ["x.com", "twitter.com"], "speed": "中", "effort": "低",
     "note": "國際品牌或科技業較適用。"},
    {"id": "medium", "name": "Medium 文章", "domains": ["medium.com"], "speed": "中", "effort": "中",
     "note": "技術分享、品牌故事；標題含品牌名。"},
    {"id": "vocus", "name": "方格子 vocus", "domains": ["vocus.cc"], "speed": "中", "effort": "中",
     "note": "繁中內容平台，權重高。"},
    {"id": "pixnet", "name": "痞客邦部落格", "domains": ["pixnet.net"], "speed": "中", "effort": "中",
     "note": "消費類品牌、心得類內容適用。"},
    {"id": "press", "name": "新聞稿發布", "domains": ["prnewswire.com", "businesswire.com", "cna.com.tw"],
     "speed": "快", "effort": "中", "note": "要有真實的新聞點（產品、合作、獎項），並標明為新聞稿。"},
    {"id": "podcast", "name": "Podcast 節目／專訪", "domains": ["podcasts.apple.com", "open.spotify.com", "soundon.fm", "firstory.me"],
     "speed": "中", "effort": "高", "note": "上行業節目受訪，節目頁標題常含品牌名。"},
    {"id": "crunchbase", "name": "Crunchbase", "domains": ["crunchbase.com"], "speed": "中", "effort": "低",
     "note": "新創、科技公司適用。"},
    {"id": "github", "name": "GitHub", "domains": ["github.com"], "speed": "中", "effort": "低",
     "note": "技術公司適用，組織名稱用品牌名。"},
    {"id": "wikipedia", "name": "維基百科", "domains": ["wikipedia.org"], "speed": "慢", "effort": "高",
     "note": "必須符合關注度標準、由中立第三方撰寫，不能自己寫宣傳內容。"},
]

TASK_STATUSES = {"todo": "待辦", "doing": "進行中", "live": "已上線", "done": "完成", "dropped": "取消"}
TASK_KINDS = {"boost": "強化既有頁面", "new": "新增頁面"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS plan_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL,
    keyword TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    due TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'todo',
    start_rank INTEGER,
    tracking INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS case_tasks (
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    task_id INTEGER NOT NULL REFERENCES plan_tasks(id) ON DELETE CASCADE,
    PRIMARY KEY (case_id, task_id)
);
CREATE INDEX IF NOT EXISTS idx_case_tasks_task ON case_tasks (task_id);
CREATE TABLE IF NOT EXISTS media_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    alias TEXT NOT NULL COLLATE NOCASE,
    mode TEXT NOT NULL CHECK (mode IN ('browser','webhook','api','zernio')),
    salon TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    identity TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'unbound' CHECK(state IN ('unbound','waiting','connected','failed','disabled')),
    message TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    verified_at TEXT NOT NULL DEFAULT '',
    channel_rev TEXT NOT NULL DEFAULT '',
    started_at INTEGER NOT NULL DEFAULT 0,
    manual INTEGER NOT NULL DEFAULT 0,
    api_subject TEXT NOT NULL DEFAULT '',
    UNIQUE(client_id,platform,alias)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_account_identity ON media_accounts
    (client_id,platform,identity,salon) WHERE mode='browser' AND identity<>'';
CREATE UNIQUE INDEX IF NOT EXISTS idx_account_external ON media_accounts
    (client_id,platform,external_id) WHERE mode='webhook';
CREATE TABLE IF NOT EXISTS task_publications (
    task_id INTEGER PRIMARY KEY REFERENCES plan_tasks(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    headline TEXT NOT NULL,
    content TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'pending', 'published', 'uploaded', 'failed')),
    request_id TEXT UNIQUE,
    callback_hash TEXT NOT NULL DEFAULT '',
    destination TEXT NOT NULL DEFAULT '',
    result_url TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    synced INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    account_id INTEGER REFERENCES media_accounts(id),
    account_label TEXT NOT NULL DEFAULT '',
    media_url TEXT NOT NULL DEFAULT '',
    public_tag TEXT NOT NULL DEFAULT ''
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _host(url_or_pattern: str) -> str:
    u = url_or_pattern if "://" in url_or_pattern else "https://" + url_or_pattern
    return normalize_url(u).split("/", 1)[0].split("?", 1)[0]


def _platform_of(url: str) -> Optional[str]:
    host = _host(url)
    for p in PLATFORMS:
        if any(host_matches(host, d) for d in p["domains"]):
            return p["id"]
    return None


class Planner:
    def __init__(self, store: Store, cfg: Config):
        self.store = store
        self.cfg = cfg
        self.conn = store.conn
        self.cases = Cases(store)
        self.conn.executescript(SCHEMA)
        # SQLite 無法直接擴充 CHECK。保留既有主鍵、任務外鍵與登入目錄。
        for table, required in (("media_accounts", "'zernio'"), ("task_publications", "'uploaded'")):
            schema = self.conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            if required not in schema:
                self._upgrade_table(table)
        with self.conn:
            if "public_tag" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(task_publications)")}:
                self.conn.execute("ALTER TABLE task_publications ADD COLUMN public_tag TEXT NOT NULL DEFAULT ''")
            self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_account_subject ON media_accounts "
                              "(client_id,platform,api_subject,external_id) WHERE mode='api' AND api_subject<>''")
            self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_account_zernio ON media_accounts "
                              "(client_id,platform,api_subject) WHERE mode='zernio' AND api_subject<>''")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_pub_account ON task_publications(account_id,state)")

    def _upgrade_table(self, table):
        conn = self.conn
        enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                start = SCHEMA.index(f"CREATE TABLE IF NOT EXISTS {table} (")
                create = SCHEMA[start:].split(";", 1)[0]
                indexes = conn.execute("SELECT sql FROM sqlite_master WHERE tbl_name=? "
                                       "AND type='index' AND sql IS NOT NULL", (table,)).fetchall()
                sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
                conn.execute(create.replace("IF NOT EXISTS " + table, table + "_new"))
                columns = ",".join(row["name"] for row in conn.execute(f"PRAGMA table_info({table})"))
                conn.execute(f"INSERT INTO {table}_new ({columns}) SELECT {columns} FROM {table}")
                conn.execute(f"DROP TABLE {table}")
                conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
                if sequence:
                    conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name=?", (sequence[0], table))
                else:
                    conn.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
                for index in indexes:
                    conn.execute(index[0])
                if conn.execute("PRAGMA foreign_key_check(task_publications)").fetchone():
                    raise sqlite3.IntegrityError("媒體帳號外鍵核對失敗")
        finally:
            conn.execute(f"PRAGMA foreign_keys={enabled}")

    # ---------------------------------------------------------------- 任務
    def tasks(self, client_id: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM plan_tasks WHERE client_id=? ORDER BY status IN ('done','dropped'), due='' , due, id",
            (client_id,),
        ).fetchall()
        tasks = {r["id"]: dict(r, cases=[]) for r in rows}
        for pub in self.conn.execute(
            "SELECT p.task_id, p.state, p.version, p.synced, p.updated_at, p.account_label FROM task_publications p "
            "JOIN plan_tasks t ON t.id=p.task_id WHERE t.client_id=?", (client_id,)
        ):
            tasks[pub["task_id"]]["publication"] = dict(pub)
        for link in self.conn.execute(
            "SELECT ct.task_id, c.id, c.title FROM case_tasks ct JOIN cases c ON c.id=ct.case_id "
            "WHERE c.client_id=? ORDER BY c.id", (client_id,)
        ):
            if link["task_id"] in tasks:
                tasks[link["task_id"]]["cases"].append({"id": link["id"], "title": link["title"]})
        return list(tasks.values())

    def get(self, task_id: int) -> Optional[Dict[str, Any]]:
        r = self.conn.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
        return dict(r) if r else None

    def tasks_for_case(self, case_id: int) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT t.id, t.title, t.status FROM case_tasks ct JOIN plan_tasks t ON t.id=ct.task_id "
            "WHERE ct.case_id=? ORDER BY t.status IN ('done','dropped'), t.id", (case_id,)
        )
        return [dict(r) for r in rows]

    def set_case_link(self, case_id: int, task_id: int, linked: bool) -> bool:
        """只允許同一客戶的案件和任務互相關聯。重複送出不重記紀錄。"""
        case, task = self.cases.get(case_id), self.get(task_id)
        if not case or not task or case["client_id"] != task["client_id"]:
            return False
        sql = ("INSERT OR IGNORE INTO case_tasks (case_id, task_id) VALUES (?,?)" if linked
               else "DELETE FROM case_tasks WHERE case_id=? AND task_id=?")
        with self.conn:
            if self.conn.execute(sql, (case_id, task_id)).rowcount:
                action = "關聯" if linked else "解除關聯"
                self.cases.log(case_id, "task", f"{action}壓制任務 #{task_id}：{task['title']}")
        return True

    def add(self, client: Dict[str, Any], kind: str, title: str, keyword: str = "", url: str = "",
            platform: str = "", ranks: Optional[Dict[str, Dict[str, int]]] = None,
            case_id: Optional[int] = None) -> int:
        now = _now()
        with self.conn:
            if case_id is not None:
                case = self.cases.get(case_id)
                if not case or case["client_id"] != client["id"]:
                    raise ValueError("找不到此客戶的案件")
            cur = self.conn.execute(
                "INSERT INTO plan_tasks (client_id, keyword, kind, platform, title, url, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (client["id"], keyword, kind, platform or (_platform_of(url) or "" if url else ""), title, url, now, now),
            )
            task_id = cur.lastrowid
            if url:
                self._sync_tracking(task_id, client, ranks or {})
            if case_id is not None:
                self.set_case_link(case_id, task_id, True)
        return task_id

    def update(self, task_id: int, client: Dict[str, Any], fields: Dict[str, str],
               ranks: Dict[str, Dict[str, int]]) -> None:
        task = self.get(task_id)
        if not task or task["client_id"] != client["id"]:
            return
        allowed = {k: v.strip() for k, v in fields.items() if k in ("status", "owner", "due", "url", "note", "title")}
        if "status" in allowed and allowed["status"] not in TASK_STATUSES:
            del allowed["status"]
        if not allowed:
            return
        url = allowed.get("url", task["url"])
        changed = normalize_url(url) != normalize_url(task["url"])
        tracking = bool(url) and allowed.get("status", task["status"]) != "dropped"
        if changed and url and not task["platform"]:
            allowed["platform"] = _platform_of(url) or ""
        allowed["updated_at"] = _now()
        sets = ", ".join(f"{k}=?" for k in allowed)
        with self.conn:
            self.conn.execute(f"UPDATE plan_tasks SET {sets} WHERE id=?", (*allowed.values(), task_id))
            if changed or tracking != bool(task["tracking"]):
                self._sync_tracking(task_id, client, ranks, task["url"])

    def _sync_tracking(self, task_id: int, client: Dict[str, Any], ranks: Dict[str, Dict[str, int]],
                       previous_url: str = "") -> None:
        """建立、更換或停止追蹤。強化任務只追蹤排名，不改變頁面的歸屬。"""
        task = self.get(task_id)
        url = task["url"] if task["status"] != "dropped" else ""
        start = current_rank(task, ranks) if url else None
        self.conn.execute("UPDATE plan_tasks SET start_rank=?, tracking=? WHERE id=?", (start, bool(url), task_id))
        if task["kind"] != "new":
            return

        # 只撤銷有來源紀錄的自動標記。舊版留下的標記一律當成人工設定。
        labels = client["labels"].copy()
        automatic = list(client.get("task_owned_urls", []))
        if previous_url and automatic:
            old_key = normalize_url(previous_url)
            old_urls = [u for u in automatic if normalize_url(u) == old_key]
            remaining = self.conn.execute(
                "SELECT url FROM plan_tasks WHERE client_id=? AND kind='new' AND status!='dropped' AND url!=''",
                (client["id"],),
            )
            if old_urls and not any(normalize_url(row["url"]) == old_key for row in remaining):
                for old in old_urls:
                    automatic.remove(old)
                    if labels.get(old) == "owned":
                        del labels[old]

        if url:
            key = normalize_url(url)
            if (not any(normalize_url(u) == key for u in labels)
                    and not any(matches_owned(key, d) for d in client["owned_domains"])):
                labels[url] = "owned"
                automatic.append(url)
        if automatic != client.get("task_owned_urls", []):
            before = client.copy()
            client["labels"] = labels
            if automatic:
                client["task_owned_urls"] = automatic
            else:
                client.pop("task_owned_urls", None)
            try:
                self.cfg.save()
            except Exception:
                # 呼叫端會回滾任務異動，記憶體裡的標記也必須一起還原。
                client.clear()
                client.update(before)
                raise

    # ---------------------------------------------------------------- 分析
    def _connected_platforms(self, client_id: str) -> set[str]:
        """只讀取本機驗證結果，發布設定變更後須重新連結 Webhook 帳號。"""
        rows = self.conn.execute(
            "SELECT * FROM media_accounts WHERE client_id=? AND state='connected' "
            "AND trim(identity)<>'' AND manual=0", (client_id,)
        ).fetchall()
        grants = GrantStore(self.cfg)
        platforms = {r["platform"] for r in rows if r["mode"] == "browser" and r["platform"] in BROWSER_AUTO
                     and browser_permitted(r)}
        for row in rows:
            if row["mode"] == "api":
                try:
                    grants.grant(row)
                    platforms.add(row["platform"])
                except (ValueError, OSError):
                    continue
        hooks = [r for r in rows if r["mode"] == "webhook"]
        if hooks:
            try:
                channel = get_channel(self.cfg, client_id)
            except (OSError, ValueError):
                # 無法核對發布設定時，保留獨立瀏覽器與既有網域的分析結果。
                return platforms
            if channel["endpoint"]:
                platforms.update(r["platform"] for r in hooks if r["channel_rev"] == channel["rev"])
        return platforms

    def analyze(self, client: Dict[str, Any]) -> Dict[str, Any]:
        target, depth = self.cfg.target, self.cfg.depth
        analyses = analyze_client(self.store, self.cfg, client)
        tasks = self.tasks(client["id"])
        task_keys = {normalize_url(t["url"]): t for t in tasks if t["url"] and t["status"] != "dropped"}
        ranks: Dict[str, Dict[str, int]] = {a["keyword"]: {r["key"]: r["rank"] for r in a["results"]} for a in analyses}

        keywords = []
        for a in analyses:
            negs = [r for r in a["results"] if r["label"] == "negative" and r["rank"] <= target]
            cands = [r for r in a["results"] if r["label"] in CONTROLLED and r["rank"] > target]
            for r in cands:
                r["task"] = task_keys.get(r["key"])
            hist = a["history"]
            keywords.append({
                "keyword": a["keyword"],
                "negatives": negs,
                "candidates": cands,
                "need": len(negs),
                "shortfall": max(0, len(negs) - len(cands)),
                "controlled_in_target": a["stats"]["ctrl_in_target"],
                "neg_blocks": [b for b in a["blocks"] if b["label"] == "negative"],
                "trend": (hist[0]["date"], hist[0]["neg_in_target"], hist[-1]["neg_in_target"]) if hist else None,
            })

        # 平台覆蓋：客戶自己的頁面最佳排名、其他人的最佳排名、是否已有帳號、是否有任務
        coverage = []
        connected = self._connected_platforms(client["id"])
        for p in PLATFORMS:
            own_best: Optional[int] = None
            own_url = ""
            any_best: Optional[int] = None
            for a in analyses:
                for r in a["results"]:
                    if _platform_of(r["url"]) != p["id"]:
                        continue
                    if any_best is None or r["rank"] < any_best:
                        any_best = r["rank"]
                    if r["label"] in CONTROLLED and (own_best is None or r["rank"] < own_best):
                        own_best, own_url = r["rank"], r["url"]
            has_account = p["id"] in connected or any(
                host_matches(_host(d), dom) for d in client["owned_domains"] for dom in p["domains"]
            )
            open_tasks = [t for t in tasks if t["platform"] == p["id"] and t["status"] not in ("done", "dropped")]
            if own_best is not None and own_best <= target:
                state = "ranked"
            elif own_best is not None:
                state = "ranked_out"
            elif has_account:
                state = "account"
            elif any_best is not None:
                state = "others"
            else:
                state = "missing"
            coverage.append({**p, "own_best": own_best, "own_url": own_url, "any_best": any_best,
                             "state": state, "open_tasks": len(open_tasks)})

        monitored = set(active_keywords(client))
        fetched = {a["keyword"]: a["fetched_at"] for a in analyses}
        for t in tasks:
            t["keyword_inactive"] = bool(t["keyword"]) and t["keyword"] not in monitored
            tracking = t["tracking"] and t["status"] != "dropped"
            t["current_rank"] = current_rank(t, ranks) if tracking else None
            t["rank_keyword"] = (t["keyword"] or best_keyword(t, ranks)) if tracking else ""
            pub = t.get("publication")
            if pub and pub["state"] == "published":
                last = fetched.get(t["keyword"], "") if t["keyword"] else max(fetched.values(), default="")
                t["awaiting_fetch"] = last <= pub["updated_at"]
        return {"keywords": keywords, "coverage": coverage, "tasks": tasks, "ranks": ranks,
                "target": target, "depth": depth, "target_label": self.cfg.target_label}


def current_rank(task: Dict[str, Any], ranks: Dict[str, Dict[str, int]]) -> Optional[int]:
    if not task.get("url"):
        return None
    key = normalize_url(task["url"])
    if task.get("keyword"):
        return ranks.get(task["keyword"], {}).get(key)
    found = [kw_ranks[key] for kw_ranks in ranks.values() if key in kw_ranks]
    return min(found) if found else None


def best_keyword(task: Dict[str, Any], ranks: Dict[str, Dict[str, int]]) -> str:
    if not task.get("url"):
        return ""
    key = normalize_url(task["url"])
    found = [(r[key], kw) for kw, r in ranks.items() if key in r]
    return min(found)[1] if found else ""
