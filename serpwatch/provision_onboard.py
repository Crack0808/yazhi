"""新註冊網域的 Cloudflare 託管與 GoDaddy 委派。僅處理建站時明確授權的批次。"""
from . import provision_delegation as public_dns, provision_dns as dns, provision_godaddy as registrar


SCHEMA = """
CREATE TABLE IF NOT EXISTS provision_delegations(
    job_id INTEGER PRIMARY KEY REFERENCES provision_jobs(id) ON DELETE CASCADE,
    account TEXT NOT NULL, zone_id TEXT NOT NULL DEFAULT '', target_ns TEXT NOT NULL DEFAULT '',
    original_ns TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new',
    activated INTEGER NOT NULL DEFAULT 0, claim TEXT NOT NULL DEFAULT '', operation TEXT NOT NULL DEFAULT ''
);
"""
STEPS = {"ownership": "核對 GoDaddy 網域", "zone": "加入 Cloudflare", "prepare": "預設根網域 A 紀錄",
         "switch": "更新 GoDaddy NS", "nameservers": "等待 NS 與 Cloudflare 生效"}
_CHANGED = "Cloudflare 區域或指派的 NS 已變更，請核對原任務與帳戶。"
_REG_CHANGED = "GoDaddy 的 NS 已變更，請核對網域，系統不會覆寫。"


class LostClaim(Exception):
    """原工作已超時，另一個執行者可能已取得工作。"""


def settings(form, token, previous):
    """未提交此選項時保留原有授權。只有明確停用才清除。"""
    mode = form.get("enroll", "godaddy" if previous else "existing")
    if mode == "existing":
        return {}
    if mode != "godaddy":
        raise ValueError("請選擇有效的網域託管方式。")
    account = form.get("cf_account", "").strip().lower() or previous.get("account", "")
    key = form.get("gd_key", "").strip()
    secret = form.get("gd_secret", "").strip()
    if not key and not secret and previous:
        key, secret = previous["key"], previous["secret"]
    if not account or not key:
        raise ValueError("自動託管需要 Cloudflare 帳戶 ID 與 GoDaddy 正式環境授權。")
    dns.verify_account(account, token)
    registrar.verify(key, secret)
    return dict(account=account, key=key, secret=secret)


def require(grant, account=None):
    if not grant or not grant.get("account") or not grant.get("key") or "secret" not in grant:
        raise ValueError("請先設定 Cloudflare 帳戶與 GoDaddy 自動託管授權。")
    if account and grant["account"] != account:
        raise ValueError("Cloudflare 帳戶與原任務不同，請先核對連線設定。")
    return grant["account"]


def _save(queue, job, status, *, zone=None, original="", activated=0, operation=""):
    # 先持久化 NS 寫入意圖。中斷後只核對結果，不盲目重送。
    with queue.app.lock, queue.conn:
        params = [status, activated, operation]
        update = "status=?, activated=?, operation=?"
        if zone:
            update += ", zone_id=?, target_ns=?, original_ns=?"
            params.extend([zone["id"], " ".join(sorted(zone["ns"])), original])
        guard = "AND status IN ('new','initializing','rejected')" if status == "submitting" else ""
        if queue.conn.execute(f"""UPDATE provision_delegations SET {update}
                WHERE job_id=? AND claim=? {guard}
                AND EXISTS(SELECT 1 FROM provision_jobs WHERE id=? AND state='running')""",
                (*params, job["id"], job["claim"], job["id"])).rowcount != 1:
            raise LostClaim()


def _fresh(domain, record, auth):
    if record["dnssec"] is True:
        raise ValueError("GoDaddy 已啟用 DNSSEC，請先核對網域簽署設定。")
    public_dns.no_ds(domain)
    return registrar.validate_new(domain, {**record, "dnssec": False}, *auth)


def _check_zone(entry, zone):
    if entry["zone_id"] and (not zone or zone["id"] != entry["zone_id"]
                              or sorted(zone["ns"]) != entry["target_ns"].split()):
        raise ValueError(_CHANGED)


def activate(queue, job, private, entry, now):
    """回傳可使用的區域 ID；等待中回傳空字串。網路呼叫期間不持有資料庫鎖。"""
    grant = private.get("delegation")
    account = require(grant, entry["account"])
    domain, token = job["domain"], private["token"]
    auth = (grant["key"], grant["secret"])
    status = entry["status"]

    def wait(message):
        queue._mark(job, "nameservers", "waiting", message + " 每 5 分鐘複查。")
        return ""

    def initializing():
        if status in ("new", "rejected"):
            _save(queue, job, "initializing")
        return wait("等待 Cloudflare 完成區域初始化。")

    queue._mark(job, "ownership")
    try:
        record = registrar.read(domain, *auth)
    except (registrar.Pending, registrar.ReadUnavailable) as exc:
        if status in ("submitting", "sent", "matched"):
            return wait("GoDaddy 正在更新網域。" if isinstance(exc, registrar.Pending) else "等待 GoDaddy 恢復查詢。")
        raise
    current = " ".join(sorted(record["ns"]))
    try:
        zone = dns.zone(domain, account, token)
    except dns.Initializing:
        return initializing()
    except dns.ReadUnavailable:
        if status in ("submitting", "sent", "matched", "initializing"):
            return wait("等待 Cloudflare 恢復查詢。")
        raise
    _check_zone(entry, zone)
    if not zone and status == "initializing":
        return wait("等待已建立的 Cloudflare 區域可供讀取。")

    if not zone or sorted(zone["ns"]) != sorted(record["ns"]):
        if status in ("submitting", "sent") and current == entry["original_ns"]:
            if entry["operation"] and not auth[1]:
                try:
                    result = registrar.operation(domain, entry["operation"], *auth)
                except registrar.ReadUnavailable:
                    return wait("等待 GoDaddy 恢復查詢。")
                except ValueError:
                    # 操作詳情可能不含網域，仍可用註冊商的實際 NS 核對結果。
                    return wait("無法核對操作回執，將繼續檢查 GoDaddy 的 NS，不會重送。")
                if result == "FAILED":
                    _save(queue, job, "rejected")
                    raise ValueError("GoDaddy 未完成 NS 更新，請核對網域保護設定與權限後重試。")
            return wait("等待 GoDaddy 確認新的 NS，不會重送。")
        if status not in ("new", "initializing", "rejected") or (entry["original_ns"] and current != entry["original_ns"]):
            raise ValueError(_REG_CHANGED)
        if zone and zone["status"] != "pending":
            raise ValueError("Cloudflare 已啟用但與 GoDaddy 的 NS 不符，請先核對委派。")
        default_dmarc = _fresh(domain, record, auth)
        if not zone:
            queue._mark(job, "zone")
            try:
                zone = dns.zone(domain, account, token, create=True)
            except dns.Initializing:
                return initializing()
            if zone["status"] != "pending":
                raise ValueError(_CHANGED)
        queue._mark(job, "prepare")
        dmarc = dns.DEFAULT_DMARC if default_dmarc else ""
        dns.prepare(domain, job["ip"], token, zone["id"], dmarc=dmarc)
        # 建區或準備 DNS 期間兩端均可能改變，送出前再核對一次。
        latest = registrar.read(domain, *auth)
        if sorted(latest["ns"]) != sorted(record["ns"]):
            raise ValueError(_REG_CHANGED)
        if _fresh(domain, latest, auth) != default_dmarc:
            raise ValueError("GoDaddy 的 DMARC 紀錄已變更，請先核對。")
        check = dns.zone(domain, account, token)
        if not check or check["id"] != zone["id"] or check["status"] != "pending" or sorted(check["ns"]) != sorted(zone["ns"]):
            raise ValueError(_CHANGED)
        dns.prepare(domain, job["ip"], token, zone["id"], dmarc=dmarc, dry_run=True)
        queue._mark(job, "switch")
        _save(queue, job, "submitting", zone=zone, original=current)
        try:
            operation = registrar.set_ns(domain, zone["ns"], *auth)
        except registrar.Rejected:
            _save(queue, job, "rejected")
            raise
        except (ValueError, OSError):
            return wait("GoDaddy 尚未確認修改結果，只核對狀態，不會重送。")
        _save(queue, job, "sent", operation=operation)
        return wait("已提交 GoDaddy，等待註冊商套用 NS。")

    # 已經指向正確 NS 的網域只讀取委派，不修改 NS 或搬移既有紀錄。
    if status != "active" and status != "matched":
        _save(queue, job, "matched", zone=zone, original=entry["original_ns"] or current)
    if zone["status"] != "active":
        return wait("GoDaddy 的 NS 已相符，等待 Cloudflare 啟用。")
    if not public_dns.delegated(domain, zone["ns"]):
        return wait("Cloudflare 已啟用，等待公開 DNS 顯示相同的 NS。")
    if status != "active":
        _save(queue, job, "active", activated=now)
        job["activated"] = now
    return zone["id"]

