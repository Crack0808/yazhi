"""逐站執行 Cloudflare、VPS、HTTPS 和 WordPress 綁定。不購買域名或發布文章。"""
from __future__ import annotations

import re
import secrets
import time
from threading import Thread
from urllib.parse import urlsplit

from . import provision_dns as dns, provision_host as host, provision_onboard as onboard
from .domain_content import location, number
from .domain_scan import normalize_domain

LIMIT = 20
STEPS = {**onboard.STEPS, "check":"檢查主機與網域", "dns":"新增 DNS", "resolve":"等待解析",
         "route":"設定網站與 SSL", "tls":"驗證 HTTPS", "create":"建立子站", "bind":"綁定發文帳號", "done":"完成"}
ACTIVE = ("queued", "running", "waiting")
SCHEMA = """
CREATE TABLE IF NOT EXISTS provision_hosts(
    client_id TEXT PRIMARY KEY, network TEXT NOT NULL, alias TEXT NOT NULL, ip TEXT NOT NULL,
    server TEXT NOT NULL, profile TEXT NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS provision_jobs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, client_id TEXT NOT NULL, domain TEXT NOT NULL,
    title TEXT NOT NULL, network TEXT NOT NULL, ip TEXT NOT NULL, server TEXT NOT NULL,
    task_key TEXT NOT NULL, state TEXT NOT NULL, step TEXT NOT NULL, detail TEXT DEFAULT '',
    started INTEGER NOT NULL, updated INTEGER NOT NULL, next_check INTEGER DEFAULT 0,
    site_id INTEGER REFERENCES content_sites(id), UNIQUE(client_id,domain)
);
CREATE INDEX IF NOT EXISTS provision_pending ON provision_jobs(state,next_check);
CREATE UNIQUE INDEX IF NOT EXISTS provision_active ON provision_jobs(domain)
 WHERE state IN ('queued','running','waiting');
"""


def parse_batch(text, network):
    main = urlsplit(network).hostname.removeprefix("www.")
    result = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        raw, _, title = line.partition("|")
        domain = normalize_domain(raw)
        if domain.removeprefix("www.") == main:
            raise ValueError("不能將主站的網域用作新站。")
        if domain.startswith("www."):
            raise ValueError("請填寫 Cloudflare 根網域，不要包含 www。")
        title = title.strip() or domain
        if not title.isprintable() or len(title) > 100 or any(c in title for c in "<>|"):
            raise ValueError("網站名稱限 100 字，請勿輸入標籤或多餘的分隔符號。")
        if domain in result and title != result[domain]:
            raise ValueError("同一網域有不同的網站名稱，請核對清單。")
        result[domain] = title
        if len(result) > LIMIT:
            raise ValueError(f"每批最多 {LIMIT} 個網域。")
    if not result:
        raise ValueError("請填寫已註冊的網域。")
    return result


class Provision:
    def __init__(self, app):
        self.app = app
        self.conn = app.store.conn
        self.conn.executescript(SCHEMA + onboard.SCHEMA)
        self.worker = False

    def config(self, cid):
        row = self.conn.execute("SELECT * FROM provision_hosts WHERE client_id=?", (cid,)).fetchone()
        return dict(row) if row else {}

    def jobs(self, cid):
        return [dict(r) for r in self.conn.execute(
            """SELECT j.id,j.domain,j.title,j.state,j.step,j.detail,j.updated,j.site_id,j.next_check,
                      s.connected,d.status AS delegation,d.original_ns,d.target_ns
                      FROM provision_jobs j LEFT JOIN content_sites s ON j.site_id=s.id AND j.client_id=s.client_id
                      LEFT JOIN provision_delegations d ON d.job_id=j.id WHERE j.client_id=?
                      ORDER BY j.state='done', j.id DESC""", (cid,))]

    def _secret(self, profile):
        if not re.fullmatch("[a-f0-9]{32}", profile):
            raise ValueError("請重新驗證主機設定。")
        return "deployment-" + profile

    def _grant(self, cfg):
        if not cfg:
            return {}
        private = self.app.direct._read(self._secret(cfg["profile"]))
        if private.get("client") != cfg["client_id"]:
            return {}
        return private.get("delegation") or {}

    def enrolled(self, cfg):
        try:
            return bool(self._grant(cfg))
        except (ValueError, OSError):
            return False

    def _guard(self, cid, revision, *, idle=False):
        self.app.refresh_config()
        cfg = self.config(cid)
        if not self.app.cfg.find(cid) or cfg.get("profile", "") != revision:
            raise ValueError("客戶或連線設定已變更，請重新整理。")
        if idle and self.conn.execute("""SELECT 1 FROM provision_jobs WHERE client_id=?
            AND state IN ('queued','running','waiting')""", (cid,)).fetchone():
            raise ValueError("仍有建站任務在進行。請等候完成或停止等待中的任務。")
        return cfg

    def _configure(self, cid, form):
        revision = form.get("revision", "")
        remove = form["action"] == "vps_remove"
        with self.app.lock:
            old = self._guard(cid, revision, idle=True)
            previous = {} if remove or form.get("enroll") == "existing" else self._grant(old)
        if not remove:
            cfg = host.settings(form.get("alias", ""), form.get("network", ""))
            token = form.get("cf_token", "").strip()
            if not token:
                raise ValueError("請輸入 Cloudflare API 權杖。")
            dns.verify(token)
            grant = onboard.settings(form, token, previous)
            cfg.update(host.run(cfg, "check"))
            profile = secrets.token_hex(16)
        with self.app.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            self._guard(cid, revision, idle=True)
            if remove:
                self.conn.execute("DELETE FROM provision_hosts WHERE client_id=?", (cid,))
            else:
                self.app.direct._save(self._secret(profile), dict(client=cid, token=token, delegation=grant, **cfg))
                self.conn.execute("""INSERT OR REPLACE INTO provision_hosts
                    (client_id,network,alias,ip,server,profile,updated) VALUES(?,?,?,?,?,?,?)""",
                    (cid, cfg["network"], cfg["alias"], cfg["ip"], cfg["server"], profile, int(time.time())))
            if old:
                (self.app.direct.root / (self._secret(old["profile"])+".json")).unlink(missing_ok=True)
        if remove:
            return "已移除本機建站授權。網站和 DNS 保持不變。"
        return "已驗證 Cloudflare、VPS 和多站點環境。" + (" GoDaddy 已連線，可選擇自動託管。" if grant else "")

    def _conflict(self, domain):
        domain = domain.removeprefix('www.')
        return self.conn.execute("""SELECT 1 FROM content_sites
            WHERE site IN (?,?) AND connected=1""", ("https://"+domain,"https://www."+domain)).fetchone()

    def _queue(self, cid, f):
        action = f["action"]
        now = int(time.time())
        with self.app.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            cfg = self._guard(cid, f.get("revision", ""))
            if not cfg:
                raise ValueError("請先連結 Cloudflare 和 VPS。")
            account = ""
            if action in ("vps_retry","vps_retry_ns","vps_stop"):
                row = self.conn.execute("SELECT * FROM provision_jobs WHERE client_id=? AND id=?",
                                        (cid,number(f.get("job")))).fetchone()
                if not row:
                    raise ValueError("找不到建站任務。")
                if action == "vps_stop":
                    if row["state"] not in ("queued","waiting"):
                        raise ValueError("任務已改變，請重新整理。")
                    self.conn.execute("UPDATE provision_jobs SET state='stopped',detail=?,updated=? WHERE id=?",
                                      ("已停止後續步驟，保留已完成的變更。",now,row["id"]))
                    return "已停止後續步驟。"
                if row["state"] not in ("failed","stopped","done"):
                    raise ValueError("任務仍在執行，請勿重複操作。")
                if any(row[k] != cfg[k] for k in ("ip","network","server")):
                    raise ValueError("與原任務的主機不同。請先核對舊網站，避免連到其他伺服器。")
                entry = self.conn.execute("SELECT account FROM provision_delegations WHERE job_id=?",
                                          (row["id"],)).fetchone()
                if action == "vps_retry_ns":
                    if (entry or row["site_id"] or row["state"] != "failed" or row["step"] != "dns"
                            or f.get("auto_ns") != "1"):
                        raise ValueError("請核對原任務，只有新增 DNS 失敗且尚未建站的任務可改用自動託管。")
                    account = onboard.require(self._grant(cfg))
                elif entry:
                    onboard.require(self._grant(cfg), entry["account"])
                names = {row["domain"]:row["title"]}
            else:
                if f.get("owned") != "1":
                    raise ValueError("請確認已註冊並有權管理清單內的網域。")
                names = parse_batch(f.get("batch", ""), cfg["network"])
                if f.get("auto_ns") == "1":
                    account = onboard.require(self._grant(cfg))
            for domain, title in names.items():
                if self._conflict(domain) or self.conn.execute("""SELECT 1 FROM provision_jobs
                    WHERE domain=? AND state IN ('queued','running','waiting')""", (domain,)).fetchone():
                    raise ValueError(f"{domain} 已連結或正在建站，請從清單移除後再送出。")
                if action in ("vps_retry", "vps_retry_ns"):
                    job_id = row["id"]
                    self.conn.execute("""UPDATE provision_jobs SET state='queued',step='check',started=?,
                        updated=?,next_check=0,detail='' WHERE id=?""", (now,now,row["id"]))
                else:
                    if self.conn.execute("SELECT 1 FROM provision_jobs WHERE domain=? AND client_id=?",
                                         (domain,cid)).fetchone():
                        raise ValueError(f"{domain} 已有紀錄，請從原任務繼續。")
                    job_id = self.conn.execute("""INSERT INTO provision_jobs
                        (client_id,domain,title,network,ip,server,task_key,state,step,started,updated)
                        VALUES(?,?,?,?,?,?,?,'queued','check',?,?)""",
                        (cid,domain,title,cfg["network"],cfg["ip"],cfg["server"],secrets.token_hex(16),now,now)).lastrowid
                if account:
                    self.conn.execute("INSERT INTO provision_delegations(job_id,account) VALUES(?,?)",
                                      (job_id, account))
        self.tick()
        return f"已排入 {len(names)} 個建站任務。可關閉頁面，請保持工作台服務運行。"

    def post(self, f):
        if not secrets.compare_digest(f.get("csrf","").encode(), self.app.publisher.csrf.encode()):
            raise ValueError("表單已失效，請重新整理。")
        cid, action = f.get("client",""), f.get("action","")
        if action in ("vps_save","vps_remove"):
            msg = self._configure(cid, f)
        elif action in ("vps_start","vps_retry","vps_retry_ns","vps_stop"):
            msg = self._queue(cid,f)
        else:
            raise ValueError("無效的建站操作。")
        keep = {}
        if action == "vps_save" and f.get("domain"):
            with self.app.lock:
                if any(r["domain"] == f["domain"] for r in self.app.content.watch.rows(cid)):
                    keep["domain"] = f["domain"]
        return location(cid, "build", msg, **keep)

    def tick(self):
        with self.app.lock, self.conn:
            if self.worker:
                return
            now = int(time.time())
            # 跨程序保留執行中的工作；服務意外結束後不擅自重送未確認的操作。
            self.conn.execute("""UPDATE provision_jobs SET state='failed', detail=?,updated=?
                WHERE state='running' AND updated<?""", ("作業中斷。請核對目前狀態，再從原任務重試。",now,now-900))
            if self.conn.execute("""SELECT 1 FROM provision_jobs WHERE state IN ('queued','waiting')
                AND next_check<=? LIMIT 1""", (now,)).fetchone():
                self.worker = True
                Thread(target=self._drain,daemon=True).start()

    def _drain(self):
        try:
            while True:
                with self.app.lock, self.conn:
                    self.conn.execute("BEGIN IMMEDIATE")
                    now = int(time.time())
                    row = self.conn.execute("""SELECT * FROM provision_jobs WHERE state IN ('queued','waiting')
                                          AND next_check<=? ORDER BY next_check,id LIMIT 1""",(now,)).fetchone()
                    if not row:
                        return
                    job = dict(row)
                    self.conn.execute("UPDATE provision_jobs SET state='running',updated=? WHERE id=?", (now,job["id"]))
                    claim = secrets.token_hex(16)
                    claimed = self.conn.execute("UPDATE provision_delegations SET claim=? WHERE job_id=?",
                                                (claim, job["id"])).rowcount
                    job["claim"] = claim if claimed else ""
                try:
                    self._execute(job)
                except onboard.LostClaim:
                    continue
                except ValueError as exc:
                    self._mark(job, job["step"], "failed", str(exc))
                except Exception:
                    self._mark(job, job["step"], "failed", "無法確認作業結果。請先核對站點與 DNS，再從原任務重試。")
        finally:
            with self.app.lock:
                self.worker = False

    def _mark(self, job, step, state="running", detail="", *, sid=None):
        job["step"] = step
        now = int(time.time())
        delegation = step == "nameservers"
        start = max(job["started"], job.get("activated", 0))
        if state == "waiting" and now-start >= (48*3600 if delegation else 3600):
            state = "failed"
            detail = detail.removesuffix(" 每 5 分鐘複查。")
            detail += (" 已等待 48 小時" if delegation else " 已等待一小時") + "，請核對設定後重試。"
        check = now + (300 if delegation else 60) if state == "waiting" else 0
        with self.app.lock, self.conn:
            changed = self.conn.execute("""UPDATE provision_jobs SET step=?,state=?,detail=?,updated=?,next_check=?,
                site_id=COALESCE(?,site_id) WHERE id=? AND state='running'
                AND COALESCE((SELECT claim FROM provision_delegations WHERE job_id=provision_jobs.id),'')=?""",
                (step,state,detail,now,check,sid,job["id"],job["claim"])).rowcount
            if not changed and state == "running":
                raise onboard.LostClaim()

    def _execute(self, job):
        cid, domain = job["client_id"],job["domain"]
        with self.app.lock:
            self.app.refresh_config()
            cfg = self.config(cid)
            if (not self.app.cfg.find(cid) or not cfg or self._conflict(domain)
                    or any(cfg[k]!=job[k] for k in ("ip","network","server"))):
                raise ValueError("網站已連結或客戶與主機設定有變，請核對後再試。")
            private = self.app.direct._read(self._secret(cfg["profile"]))
            entry = self.conn.execute("SELECT * FROM provision_delegations WHERE job_id=?",
                                      (job["id"],)).fetchone()
        if (private.get("client") != cid or not private.get("token")
                or any(cfg[k]!=private.get(k) for k in ("alias","network","ip","server"))):
            raise ValueError("建站授權不符，請重新驗證。")
        request = dict(domain=domain,title=job["title"],key=job["task_key"])
        token = private["token"]
        resume = job["step"]
        if resume == "check" or (resume == "nameservers" and entry and entry["status"] == "initializing"):
            host.run(cfg,"check",**request)
        opts = {}
        if entry:
            job["activated"] = entry["activated"]
            if resume in ("check", "nameservers"):
                zone_id = onboard.activate(self, job, private, entry, int(time.time()))
                if not zone_id:
                    return
                if resume == "nameservers" and entry["status"] != "initializing":
                    self._mark(job, "check")
                    host.run(cfg, "check", **request)
            elif entry["status"] != "active":
                raise ValueError("請先核對 NS 和 Cloudflare 託管狀態。")
            else:
                zone_id = entry["zone_id"]
            opts["zone_id"] = zone_id
        if resume in ("check", "nameservers"):
            self._mark(job,"dns")
            dns.ensure(domain,cfg["ip"],token,**opts)
        elif dns.ensure(domain,cfg["ip"],token,dry_run=True,**opts) != "exists":
            raise ValueError("等待期間 DNS 紀錄有變，請核對後重試。")
        self._mark(job, "resolve")
        if not host.resolves(domain,cfg["ip"]):
            return self._mark(job, "tls" if resume=="tls" else "resolve", "waiting",
                              "等待 DNS 指向指定 IP，約每分鐘複查。")
        if resume != "tls":
            self._mark(job,"route")
            host.run(cfg,"route",**request)
        self._mark(job,"tls")
        if not host.proves_route(domain,cfg["ip"],job["task_key"]):
            return self._mark(job,"tls","waiting","等待有效憑證與正確的站點識別碼，約每分鐘複查。")
        self._mark(job,"create")
        with self.app.lock:
            if self._conflict(domain):
                raise ValueError("此網域已連結網站，已停止建立帳號。")
        result = host.run(cfg,"create",**request)
        self._mark(job,"bind")
        if not host.resolves(domain,cfg["ip"]) or not host.proves_route(domain,cfg["ip"],job["task_key"]):
            raise ValueError("站址驗證有變，未傳送發文憑證。請核對 DNS 和網站後重試。")
        sid = self.app.content.bind_provisioned(cid, "https://"+domain, result["username"],result["password"])
        self._mark(job,"done","done","已驗證 HTTPS 與 WordPress 發文權限。",sid=sid)
