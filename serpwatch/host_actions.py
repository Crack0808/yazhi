"""工作台自助建頁平台查詢。所有對外請求均由獨立操作觸發。"""
from secrets import compare_digest
from urllib.parse import urlencode

from . import host_directory, host_health, host_reference, host_search, host_tavily, search_grant, tavily_grant
from .classify import normalize_url
from .hosts import SERVICES, match_service, selection

PATH = "/plan/hosts"
TABS = ("rank", "directory", "tracked", "tavily")
_GRANTS = {"save_key": search_grant, "remove_key": search_grant,
           "save_tavily": tavily_grant, "remove_tavily": tavily_grant}


def location(cid, term="", days=7, tab="rank", msg="", topic="", top=host_tavily.DEFAULT_TOP):
    params = {"client": cid, "days": days, "tab": tab}
    if term:
        params["keyword"] = term
    if tab == "tavily" and topic:
        host_tavily.check_topic(topic)
        params["topic"] = topic
    if tab == "tavily" and top != host_tavily.DEFAULT_TOP:
        params["top"] = host_tavily.rank_limit(top)
    if msg:
        params["msg"] = msg
    return PATH + "?" + urlencode(params)


def params(client, values):
    term = values.get("keyword", "").strip()
    raw = values.get("days", "7")
    tab = values.get("tab", "rank")
    if raw not in ("3", "7", "30") or tab not in TABS:
        raise ValueError("請重新選擇查詢期間或頁籤。")
    if tab == "tavily" and "topic" in values:
        host_tavily.check_topic(values["topic"])
    selection(client, term, int(raw))
    return term, int(raw), tab


def _track(app, client, values):
    term = values.get("track_keyword", "").strip()
    page = values.get("url", "").strip()
    service = match_service(page)
    if not term or not service or values.get("owned") != "1":
        raise ValueError("請選擇監控關鍵字，並確認你有權管理這個公開建頁平台的網站。")
    selection(client, term, 7)
    cid = client["id"]
    candidate = dict(client_id=cid, kind="new", tracking=1, url=page)
    # 檢查使用者的可控聲明，保留既有人工標記的優先權。
    owner = dict(client, task_owned_urls=[page])
    if not host_health.eligible(owner, candidate):
        raise ValueError("請填入可控頁面的 HTTPS 公開網址，不含參數與片段。若有人工標記，請先核對歸屬。")
    key = normalize_url(page)
    for row in app.planner.tasks(cid):
        if row["tracking"] and row["keyword"] == term and normalize_url(row["url"]) == key:
            return f"這個網址已在任務 #{row['id']} 追蹤。"
    latest = app.store.conn.execute("""SELECT id FROM runs WHERE client_id=? AND keyword=? AND provider!='demo'
        AND fetched_at<=strftime('%Y-%m-%dT%H:%M:%S','now','localtime')
        ORDER BY fetched_at DESC, id DESC LIMIT 1""", (cid, term)).fetchone()
    ranks = {}
    if latest:
        for result in app.store.results(latest["id"]):
            if match_service(result["url"]) == service and normalize_url(result["url"]) == key:
                ranks[term] = {key: result["rank"]}
                break
    task = app.planner.add(client, "new", f"{SERVICES[service].name} · {term}", term, page, ranks=ranks)
    return f"已加入任務 #{task}，後續會依搜尋快照追蹤此網址。"


class HostActions:
    def __init__(self, app):
        self.app = app
        self.pending = set()

    def post(self, form):
        app = self.app
        if not compare_digest(form.get("csrf", "").encode(), app.publisher.csrf.encode()):
            raise ValueError("表單已失效，請重新整理。")
        cid, action = form.get("client", ""), form.get("action", "")
        tavily_search = action in ("tavily_search", "tavily_keyless", "tavily_once")
        with app.lock:
            app.refresh_config()
            cfg = app.cfg
            client = cfg.find(cid)
            if not client:
                raise ValueError("找不到客戶。")
            term, days, tab = params(client, form)
            topic = form.get("topic", "") if tab == "tavily" else ""
            top = host_tavily.rank_limit(form.get("top", host_tavily.DEFAULT_TOP))
            if action == "track":
                return location(cid, term, days, "tracked", _track(app, client, form))
            if action == "refresh":
                if not term:
                    raise ValueError("請先選擇一個監控關鍵字，再更新排名。")
                if host_search.recent(app.store, cid, term):
                    return location(cid, term, days, "rank", "已沿用 5 分鐘內的搜尋快照，沒有再次使用額度。")
                job = (action, cid, term)
            elif action == "health":
                task = form.get("task", "")
                if not task.isdecimal() or len(task) > 18:
                    raise ValueError("請選擇有效的追蹤任務。")
                job = (action, cid, int(task))
            elif tavily_search:
                rounds = host_tavily.round_count(form.get("rounds", "1"))
                once = form.get("api_key", "").strip() if action == "tavily_once" else None
                if once is not None:
                    tavily_grant.validate(once)
                if host_tavily.recent(app.store, topic):
                    return location(cid, term, days, tab, "已沿用 5 分鐘內的搜尋結果，沒有再次查詢 Tavily。", topic, top)
                previous = host_tavily.exclusions(app.store, topic)
                offset = host_tavily.next_offset(app.store, topic)
                job = ("tavily_search", topic)
            elif action in _GRANTS:
                grant = _GRANTS[action]
                provider = "Tavily" if grant is tavily_grant else "SerpAPI"
                tab = "tavily" if grant is tavily_grant else "rank"
                job = ("grant", provider)
            elif action in ("discover", "majestic"):
                job = (action,)
            else:
                raise ValueError("無效的查詢操作。")
            if job in self.pending:
                raise ValueError("正在處理相同的要求，請稍後重新整理。")
            self.pending.add(job)
        try:
            if action == "refresh":
                page = host_search.search(cfg, term)
            elif action == "discover":
                items = host_directory.discover()
            elif tavily_search:
                items = host_tavily.search(cfg, topic, previous, keyless=action == "tavily_keyless",
                                           once=once, rounds=rounds, offset=offset)
            elif action == "majestic":
                host_reference.update(cfg)
                return location(cid, term, days, "tavily", "已更新 Majestic Million 網域參考資料。", topic, top)
            elif action in _GRANTS and action.startswith("save_"):
                value = form.get("api_key", "").strip()
                grant.verify(value)
            elif action == "health":
                msg = host_health.check(app, cid, job[2])
                return location(cid, term, days, "tracked", f"任務 #{job[2]} · {msg}")
            with app.lock:
                app.refresh_config()
                if app.cfg is not cfg or not cfg.find(cid):
                    raise ValueError("設定已變更，請重新整理後核對。")
                params(cfg.find(cid), form)
                if action == "refresh":
                    host_search.store_search(app.store, cid, term, page)
                    msg, tab = "已更新排名快照，未發布內容或傳送通知。", "rank"
                elif action == "discover":
                    host_search.save_directory(app.store, items)
                    count = len(host_search.directory(app.store)["tools"])
                    msg, tab = f"公開目錄已更新，有 {count} 項建站工具待核實。", "directory"
                elif tavily_search:
                    host_tavily.save(app.store, topic, items)
                    msg = f"已分析 {len(items.rows)} 個來源網域，共送出 {items.discovery.requests} 次 Tavily 查詢。"
                    if items.discovery.partial:
                        msg += "部分查詢未完成，已停止後續請求並保留取得的結果。"
                elif action.startswith("save_"):
                    grant.save(cfg, value)
                    msg = f"已驗證並儲存本機共用的 {provider} 金鑰。尚未執行搜尋。"
                else:
                    grant.remove(cfg)
                    msg = f"已移除工作台儲存的 {provider} 金鑰。若已設定環境變數，仍會沿用。"
            return location(cid, term, days, tab, msg, topic, top)
        finally:
            with app.lock:
                self.pending.discard(job)

