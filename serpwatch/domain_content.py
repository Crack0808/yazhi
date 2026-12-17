"""WordPress 站點、長短文及 Search Console 記錄。憑證只放在本機授權目錄。"""
from __future__ import annotations

import re
import secrets
import sqlite3
import time
from datetime import datetime
from urllib.parse import urlencode

from . import domain_gsc, domain_wp
from .config import active_keywords
from .domain_watch import Watch, DAY, watch_names

KINDS = {"long": "長文", "short": "短文"}
STALE = "資料已變更，請重新整理後再試。"
SCHEMA = """
CREATE TABLE IF NOT EXISTS content_sites(
 id INTEGER PRIMARY KEY AUTOINCREMENT, client_id TEXT NOT NULL, site TEXT NOT NULL,
 identity TEXT NOT NULL, profile TEXT NOT NULL, connected INTEGER NOT NULL DEFAULT 1,
 prop TEXT NOT NULL DEFAULT '', sitemap TEXT NOT NULL DEFAULT '', submitted TEXT NOT NULL DEFAULT '',
 version INTEGER NOT NULL DEFAULT 1, UNIQUE(client_id,site)
);
CREATE TABLE IF NOT EXISTS content_articles(
 id INTEGER PRIMARY KEY AUTOINCREMENT, client_id TEXT NOT NULL,
 site_id INTEGER REFERENCES content_sites(id), nonce TEXT NOT NULL,
 kind TEXT NOT NULL, keyword TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 state TEXT DEFAULT 'draft', version INTEGER DEFAULT 1, updated_at TEXT NOT NULL,
 post_id INTEGER DEFAULT 0, url TEXT DEFAULT '', published_at TEXT DEFAULT '',
 error TEXT DEFAULT '', inspection TEXT DEFAULT '', coverage TEXT DEFAULT '',
 inspected INTEGER DEFAULT 0, next_check INTEGER DEFAULT 0, UNIQUE(client_id,nonce)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_wp_post ON content_articles(site_id, post_id) WHERE post_id>0;
"""


def now():
    return datetime.now().isoformat(timespec="seconds")


def number(value):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", str(value)):
        raise ValueError("請確認編號。")
    return int(value)


def location(cid, tab, msg="", **params):
    return "/domains?" + urlencode(dict(client=cid, tab=tab, msg=msg, **params))


class Content:
    def __init__(self, app):
        self.app = app
        self.conn = app.store.conn
        self.watch = Watch(app.store, app.lock)
        self.conn.executescript(SCHEMA)
        self.publishing = set()
        self.checking = set()

    def sites(self, cid):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM content_sites WHERE client_id=? ORDER BY connected DESC,id DESC", (cid,))]

    def articles(self, cid):
        return [dict(r) for r in self.conn.execute(
            """SELECT a.id,a.kind,a.title,a.keyword,a.site_id,a.state,a.published_at,a.url,
            a.updated_at,a.inspected,a.inspection,a.version,s.site,s.prop
            FROM content_articles a LEFT JOIN content_sites s ON s.id=a.site_id AND s.client_id=a.client_id
            WHERE a.client_id=? ORDER BY a.updated_at DESC,a.id DESC""", (cid,))]

    def _get(self, table, cid, key, version=None):
        row = self.conn.execute(f"SELECT * FROM {table} WHERE client_id=? AND id=?", (cid, number(key))).fetchone()
        if not row or (version is not None and str(row["version"]) != str(version)):
            raise ValueError(STALE)
        return dict(row)

    def article(self, cid, key, version=None):
        return self._get("content_articles", cid, key, version)

    def site(self, cid, key, version=None):
        return self._get("content_sites", cid, key, version)

    def _key(self, site):
        if not re.fullmatch("[0-9a-f]{32}", site["profile"]):
            raise ValueError("網站授權資料有誤。")
        return "wp-" + site["profile"]

    def _grant(self, site):
        data = self.app.direct._read(self._key(site))
        if (not site["connected"] or data.get("site") != site["site"] or data.get("client") != site["client_id"]
                or not data.get("username") or not data.get("password")):
            raise ValueError("請重新連結 WordPress 網站。")
        return data

    def _busy(self, site):
        if self.conn.execute("SELECT 1 FROM content_articles WHERE site_id=? AND state='pending'",
                             (site["id"],)).fetchone():
            raise ValueError("網站有正在發布的文章，請先核對發布結果。")

    def connect(self, cid, f):
        self._bind_wordpress(cid, f.get("site", ""), f.get("username", ""), f.get("password", ""),
                             provisioned=False)
        return location(cid, "sites", "已驗證 WordPress 發布權限。")

    def bind_provisioned(self, cid: str, url: str, username: str, password: str) -> int:
        """建站完成後綁定正式站址。重試僅回傳原站點編號，不讀取或更換原授權。"""
        return self._bind_wordpress(cid, url, username, password, provisioned=True)

    def _binding_site(self, cid, url, provisioned):
        self.app.refresh_config()
        if not self.app.cfg.find(cid):
            raise ValueError(STALE)
        if provisioned and self.conn.execute(
            "SELECT 1 FROM content_sites WHERE site=? AND connected=1 AND client_id<>?", (url, cid)
        ).fetchone():
            raise ValueError("此 WordPress 站址已連結其他客戶，無法自動綁定。")
        row = self.conn.execute("SELECT * FROM content_sites WHERE client_id=? AND site=?", (cid, url)).fetchone()
        return dict(row) if row else None

    def _bind_wordpress(self, cid, url, username, password, *, provisioned):
        url = domain_wp.normalize_site(url)
        user = username.strip() if isinstance(username, str) else ""
        password = password.strip() if isinstance(password, str) else ""
        with self.app.lock:
            existing = self._binding_site(cid, url, provisioned)
            if provisioned and existing and existing["connected"]:
                return existing["id"]
            if not user or not password or len(user) > 150 or len(password) > 256:
                raise ValueError("請填寫 WordPress 使用者名稱和應用程式密碼。")
            if existing and existing["connected"]:
                raise ValueError("此網站已連結。如要更換使用者，請先解除連結。")
        identity = domain_wp.verify_site(url, user, password)
        with self.app.lock, self.conn:
            # 網路驗證期間其他工作台可能已完成綁定，寫入前以同一筆交易重新檢查。
            self.conn.execute("BEGIN IMMEDIATE")
            current = self._binding_site(cid, url, provisioned)
            if provisioned and current and current["connected"]:
                return current["id"]
            if current != existing:
                raise ValueError(STALE)
            profile = secrets.token_hex(16)
            if existing:
                sid = existing["id"]
                self.conn.execute("""UPDATE content_sites SET profile=?,identity=?,connected=1,version=version+1
                                     WHERE id=?""", (profile, identity, sid))
            else:
                sid = self.conn.execute("INSERT INTO content_sites(client_id, site, identity, profile) VALUES (?,?,?,?)",
                                        (cid, url, identity, profile)).lastrowid
            self.app.direct._save("wp-"+profile, dict(client=cid, site=url, username=user, password=password))
        return sid

    def configure(self, cid, f, action):
        with self.app.lock:
            site = self.site(cid, f.get("site_id"), f.get("version", ""))
            key = self._key(site)
            if action == "disconnect":
                self._busy(site)
                with self.conn:
                    self.conn.execute("""UPDATE content_sites SET connected=0,prop='',sitemap='',submitted='',
                                         version=version+1 WHERE id=?""", (site["id"],))
                    (self.app.direct.root / (key+".json")).unlink(missing_ok=True)
                return location(cid, "sites", "已移除本機授權，保留文章與歷史紀錄。")
            data = self._grant(site)
        if action == "link_gsc":
            data["gsc"] = domain_gsc.verify(site["site"], f.get("prop", "").strip(), f.get("grant", ""))
            message = "已連結 Search Console，每日檢查已公開文章。"
        elif action == "unlink_gsc":
            data.pop("gsc", None)
            message = "已移除 Search Console 授權。"
        elif action == "sitemap" and data.get("gsc"):
            url = f.get("sitemap", "").strip()
            if (len(url) > 2048 or not url.startswith(site["site"] + "/")
                    or any(part in url for part in ("\\", "#", "..", "\n", "\r"))):
                raise ValueError("請輸入此 WordPress 網站的 Sitemap 完整網址。")
            domain_gsc.submit(data["gsc"], url)
            with self.app.lock, self.conn:
                self.site(cid, site["id"], site["version"])
                self.conn.execute("UPDATE content_sites SET sitemap=?,submitted=?,version=version+1 WHERE id=?",
                                  (url, now(), site["id"]))
            return location(cid, "sites", "已將 Sitemap 提交給 Google，請在 Search Console 查看處理結果。")
        else:
            raise ValueError("請確認 Search Console 連結。")
        with self.app.lock, self.conn:
            self.site(cid, site["id"], site["version"])
            self.conn.execute("""UPDATE content_sites SET prop=?,sitemap='',submitted='',version=version+1 WHERE id=?""",
                              (data.get("gsc", {}).get("prop", ""), site["id"]))
            self.conn.execute("UPDATE content_articles SET next_check=0 WHERE site_id=?", (site["id"],))
            self.app.direct._save(key, data)
        return location(cid, "sites", message)

    def save(self, cid, f, publish):
        title, body = f.get("title", "").strip(), f.get("body", "").strip()
        kind, keyword = f.get("kind"), f.get("keyword", "").strip()
        nonce = f.get("nonce", "")
        if not title or not body or len(title) > 200 or len(body) > 120000 or "\0" in title+body:
            raise ValueError("請填寫標題與內文，標題最多 200 字，內文最多 12 萬字。")
        if kind not in KINDS or not re.fullmatch("[0-9a-f]{32}", nonce):
            raise ValueError("文章表單無效，請重新整理。")
        with self.app.lock, self.conn:
            client = self.app.cfg.find(cid)
            if not client or (keyword and keyword not in active_keywords(client)) or (publish and not keyword):
                raise ValueError("請選擇此客戶正在監控的關鍵字。")
            old = self.article(cid, f["article"], f.get("version", "")) if f.get("article") else None
            if old and (old["state"] in ("pending", "unknown") or old["nonce"] != nonce):
                raise ValueError(STALE)
            site = self.site(cid, f["site_id"]) if f.get("site_id") else None
            sid = site["id"] if site else None
            if old and old["post_id"] and old["site_id"] != sid:
                raise ValueError("已發布的文章不可更換網站。")
            if publish:
                if not site:
                    raise ValueError("請先連結並選擇 WordPress 網站。")
                if f.get("site_version") != str(site["version"]):
                    raise ValueError("網站授權已變更，請重新確認發布帳號。")
                grant = self._grant(site)
            state = "pending" if publish else "draft"
            fields = (sid, kind, keyword, title, body, state, now())
            if old:
                aid = old["id"]
                self.conn.execute("""UPDATE content_articles SET site_id=?,kind=?,keyword=?,title=?,body=?,
                    state=?,updated_at=?,error='',version=version+1 WHERE id=?""", fields+(aid,))
            else:
                try:
                    aid = self.conn.execute("""INSERT INTO content_articles
                        (site_id,kind,keyword,title,body,state,updated_at,client_id,nonce)
                        VALUES(?,?,?,?,?,?,?,?,?)""", fields+(cid,nonce)).lastrowid
                except sqlite3.IntegrityError:
                    raise ValueError("這份表單已儲存，請回到文章清單查看。") from None
            if publish:
                self.publishing.add(aid)
        if not publish:
            return location(cid, "articles", "草稿已儲存在本機。", article=aid)
        try:
            try:
                result = domain_wp.publish_post(site["site"], grant["username"], grant["password"], title, body,
                                                old["post_id"] if old else 0)
                return self._record(cid, aid, result)
            except (ValueError, OSError, sqlite3.Error) as exc:
                error = str(exc) if isinstance(exc, ValueError) else "無法確認發布回執。"
                with self.app.lock, self.conn:
                    self.conn.execute("UPDATE content_articles SET state='unknown',error=?,version=version+1 WHERE id=?",
                                      (error, aid))
                return location(cid, "articles", article=aid)
        finally:
            with self.app.lock:
                self.publishing.discard(aid)

    def _record(self, cid, aid, result, version=None):
        with self.app.lock, self.conn:
            article = self.article(cid, aid, version)
            pid = number(result["post_id"])
            if article["post_id"] and article["post_id"] != pid:
                raise ValueError("文章編號與既有紀錄不符。")
            if self.conn.execute("SELECT 1 FROM content_articles WHERE site_id=? AND post_id=? AND id!=?",
                                 (article["site_id"], pid, aid)).fetchone():
                raise ValueError("此 WordPress 文章已由另一筆紀錄追蹤。")
            self.conn.execute("""UPDATE content_articles SET state='published',url=?,post_id=?,published_at=?,
                updated_at=?,error='',inspection='',coverage='',inspected=0,next_check=0,version=version+1 WHERE id=?""",
                (result["url"], pid, now(), now(), aid))
        return location(cid, "articles", "WordPress 已確認公開，Google 收錄狀態待查。", article=aid)

    def reconcile(self, cid, f):
        with self.app.lock:
            article = self.article(cid, f.get("article"), f.get("version", ""))
            aid = article["id"]
            if article["state"] not in ("unknown", "pending") or aid in self.publishing:
                raise ValueError(STALE)
            if f.get("action") == "reset":
                if f.get("confirmed") != "1":
                    raise ValueError("請先確認 WordPress 沒有發布這次稿件。")
                with self.conn:
                    self.conn.execute("UPDATE content_articles SET state='draft',error='',version=version+1 WHERE id=?",
                                      (aid,))
                return location(cid, "articles", "已退回本機草稿。", article=aid)
            site = self.site(cid, article["site_id"])
            data = self._grant(site)
        result = domain_wp.read_post(site["site"], data["username"], data["password"], number(f.get("post_id")),
                                     expected=(article["title"], article["body"]))
        return self._record(cid, aid, result, article["version"])

    def _inspection_grant(self, site):
        grant = self._grant(site).get("gsc")
        if not isinstance(grant, dict) or grant.get("prop") != site["prop"]:
            raise ValueError("請重新連結 Search Console。")
        return grant

    def _record_inspection(self, item, status, detail):
        checked = int(time.time())
        return self.conn.execute("""UPDATE content_articles SET inspection=?,coverage=?,inspected=?,next_check=?
            WHERE id=? AND client_id=? AND version=? AND site_id=? AND url=? AND state='published' AND inspected=?""",
            (status, detail, checked, checked+DAY, item["id"], item["client_id"], item["version"],
             item["site_id"], item["url"], item["inspected"])).rowcount

    def inspect(self, cid, aid, *, scheduled_version=None):
        with self.app.lock:
            item = self.article(cid, aid, scheduled_version)
            if scheduled_version is not None and item["next_check"] > time.time():
                return
            site = self.site(cid, item["site_id"])
            if not site["connected"] or not site["prop"] or not item["url"] or item["state"] != "published":
                raise ValueError("請先連結 Search Console，並確認文章已公開。")
            if item["id"] in self.checking:
                raise ValueError("這篇文章正在檢查中。")
            try:
                grant = self._inspection_grant(site)
            except (ValueError, OSError) as exc:
                if scheduled_version is None:
                    raise
                detail = str(exc) if isinstance(exc, ValueError) else "無法讀取本機授權，請稍後再試。"
                with self.conn:
                    self._record_inspection(item, "error", detail)
                return
            self.checking.add(item["id"])
        try:
            try:
                result = domain_gsc.inspect(grant, item["url"])
            except (ValueError, OSError) as exc:
                error = str(exc) if isinstance(exc, ValueError) else "無法檢查，請稍後再試。"
                result = {"status": "error", "detail": error}
            with self.app.lock, self.conn:
                # 提交 Sitemap 也會更新網站版本。只核對檢查實際使用的網站與授權，包含同一資源換金鑰。
                self.conn.execute("BEGIN IMMEDIATE")
                try:
                    current = self.site(cid, site["id"])
                    valid = (current["profile"] == site["profile"] and current["site"] == site["site"]
                             and self._inspection_grant(current) == grant)
                except (ValueError, OSError):
                    valid = False
                if not valid or not self._record_inspection(item, result["status"], result["detail"]):
                    return location(cid, "articles", "網站授權或文章已變更，已略過這次檢查結果。", article=item["id"])
            return location(cid, "articles", article=item["id"])
        finally:
            with self.app.lock:
                self.checking.discard(item["id"])

    def tick(self):
        with self.app.lock:
            self.app.refresh_config()
            clients = list(self.app.cfg.clients)
        self.watch.tick(clients)
        with self.app.lock:
            if not clients:
                return
            ids = [c["id"] for c in clients]
            placeholders = ",".join("?" for _ in ids)
            queue = self.conn.execute(f"""SELECT a.id,a.client_id,a.version FROM content_articles a
                JOIN content_sites s ON s.id=a.site_id AND s.client_id=a.client_id
                WHERE s.connected=1 AND s.prop<>'' AND a.state='published' AND a.next_check<=?
                AND a.client_id IN ({placeholders}) ORDER BY a.next_check, a.id LIMIT 10""",
                [int(time.time()), *ids]).fetchall()
        for item in queue:
            try:
                self.inspect(item["client_id"], item["id"], scheduled_version=item["version"])
            except ValueError:
                # 排隊後文章可能已改版、解除連結或正在手動檢查，保留目前狀態。
                continue

    def post(self, f):
        if not secrets.compare_digest(f.get("csrf", "").encode(), self.app.publisher.csrf.encode()):
            raise ValueError("表單已失效，請重新整理。")
        cid, action = f.get("client", ""), f.get("action", "")
        with self.app.lock:
            self.app.refresh_config()
            if not self.app.cfg.find(cid):
                raise ValueError("找不到客戶。")
        if action == "connect":
            return self.connect(cid, f)
        if action in ("disconnect", "link_gsc", "unlink_gsc", "sitemap"):
            return self.configure(cid, f, action)
        if action in ("save", "publish"):
            return self.save(cid, f, action == "publish")
        if action in ("recover", "reset"):
            return self.reconcile(cid, f)
        if action == "inspect":
            return self.inspect(cid, f.get("article"))
        if action == "scan":
            msg = self.watch.start(cid, settings=dict(suffix=f.get("suffix", ""), terms=f.get("terms", ""),
                                                       feed=f.get("feed")=="1", daily=f.get("daily")=="1"))
        elif action == "import":
            names = watch_names(f.get("domains", ""), f.get("variants") == "1")
            msg = self.watch.start(cid, names=names)
        else:
            msg = self.watch.change(cid, action, f.get("domain", ""))
        return location(cid, "scan", msg)
