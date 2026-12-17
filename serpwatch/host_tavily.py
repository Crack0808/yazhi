"""搜尋新建頁服務，依公開文件判斷建頁入口與託管網域。所有客戶共用結果。"""
import math
import re
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from typing import Union
from urllib.parse import urlsplit

from . import host_reference, sitewide_tags, tag_catalog, tag_editors, tag_guides, tavily_grant
from .builder_discovery import Discovery, KNOWN, site_info
from .builder_links import publisher
from .builder_queries import AUTHORS, CATALOG, MIXED, ROUND_OPTIONS, SITEWIDE, TAGS, TOPICS, rotation, round_count
from .direct_http import APIError, request
from .domain_scan import normalize_domain
from .host_entries import ENTRIES, identify, mentioned
from .hosts import SERVICES
from .publish_transport import valid_result_url


SOURCE = "https://majestic.com/reports/majestic-million"
DEFAULT_TOP = 10000
RANK_LIMITS = (100, 1000, DEFAULT_TOP, 100000, 1000000)
LICENSE = "https://creativecommons.org/licenses/by/3.0/"
_TAG_MODULES = {TAGS: tag_guides, CATALOG: tag_catalog, AUTHORS: tag_editors, SITEWIDE: sitewide_tags}
_TAG_SCANS = {TAGS: tag_guides.TagGuides, CATALOG: tag_catalog.TagCatalog, AUTHORS: tag_editors.TagEditors,
              SITEWIDE: sitewide_tags.SitewideTags}
_ERROR = "無法取得 Tavily 搜尋結果，請檢查連線或稍後再試。已保留上次結果。"
_RESERVED = {"localhost", "local", "internal", "localdomain", "home", "lan", "arpa", "onion",
             "invalid", "example", "test", "alt"}


def check_topic(topic):
    if topic not in TOPICS:
        raise ValueError("請選擇可用的 Tavily 搜尋主題。")


def rank_limit(value):
    if str(value) not in {str(n) for n in RANK_LIMITS}:
        raise ValueError("請重新選擇外鏈排名門檻。")
    return int(value)


def _candidate(row, key):
    """只保留標題、HTTPS 來源及相關性，移除查詢參數、片段及不適合展示的網址。"""
    if not isinstance(row, dict):
        return None
    url, title = row.get("url"), row.get("title")
    if not isinstance(title, str) or not isinstance(url, str) or not title.strip() or len(url) > 2048:
        return None
    if ((key and (key in url or key in title)) or "tvly-" in (url + title).lower()
            or not url.isprintable() or not valid_result_url(url)):
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() != parts.hostname or not parts.hostname.isascii():
        return None
    try:
        domain = normalize_domain(parts.hostname.removeprefix("www."))
    except ValueError:
        return None
    if (domain.split(".")[-1] in _RESERVED or "xn--" in domain or parts.path.startswith("//")
            or re.search(r"(?i)%0[ad]|%5c|%2f|%2e", parts.path) or ".." in parts.path.split("/")):
        return None
    title = " ".join(title.split())[:170]
    if not title.isprintable():
        return None
    score = row.get("score")
    if type(score) not in (int, float) or not 0 <= score <= 1 or not math.isfinite(score):
        score = None
    return dict(domain=domain, url="https://" + parts.hostname + parts.path, title=title, score=score)


@dataclass
class SearchBatch:
    rows: list
    discovery: Union[Discovery, tag_guides.TagGuides, tag_catalog.TagCatalog, tag_editors.TagEditors, sitewide_tags.SitewideTags]
    rounds: list = field(default_factory=list)
    planned: int = 1
    offset: int = 0


def _query(key, query, **scope):
    # 只有明確選用免金鑰模式才傳入 None，兩種授權不會互相回退。
    auth = {"headers": {"X-Tavily-Access-Mode": "keyless"}} if key is None else {"token": key}
    try:
        data, _ = request("POST", "https://api.tavily.com/search", **auth, timeout=30, max_bytes=8 * 1024 * 1024,
                          json_body=dict(query=query, search_depth="basic", auto_parameters=False,
                                         max_results=20, include_answer=False, include_raw_content="markdown", **scope))
    except APIError as exc:
        if key is None and exc.status in (401, 403, 429, 432, 433):
            info = exc.data.get("error")
            retry = info.get("retry_after_seconds") if isinstance(info, dict) else None
            if type(retry) is int and 1 <= retry <= 86400:
                raise ValueError(f"Tavily 免金鑰搜尋暫時受限，請在 {retry} 秒後重試。已保留上次結果。") from None
            raise ValueError("Tavily 免金鑰搜尋暫時受限，請稍後再試或另行設定金鑰。已保留上次結果。") from None
        if exc.status in (401, 403):
            raise ValueError("Tavily 未接受金鑰，請重新驗證。") from None
        if exc.status in (429, 432, 433):
            raise ValueError("Tavily 查詢受限，請檢查帳戶額度或稍後再試。已保留上次結果。") from None
        raise ValueError(_ERROR) from None
    except Exception:
        raise ValueError(_ERROR) from None
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) > 20 or any(k in data for k in ("error", "detail", "errors")):
        raise ValueError(_ERROR)
    return rows


def exclusions(store, topic):
    """避開最近已找到的服務，跨主題搜尋也會避開單一主題找到的平台。"""
    check_topic(topic)
    since = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
    if topic in (AUTHORS, CATALOG, SITEWIDE):
        return [s["domain"] for s in _TAG_MODULES[topic].sites(store.conn) if s["seen"] >= since][:150]
    if topic == TAGS:
        return [domain for domain, url in store.conn.execute(
            "SELECT domain,author_guide FROM tag_guides WHERE fetched_at>=? ORDER BY fetched_at DESC LIMIT 150", (since,))
            if domain and tag_guides.owner(url) == domain]
    providers = store.conn.execute("""SELECT provider FROM builder_finds
        WHERE (topic=? OR ?) AND fetched_at>=? GROUP BY provider
        ORDER BY MAX(fetched_at) DESC,provider LIMIT 150""", (topic, topic == MIXED, since))
    return [name for (name,) in providers if publisher("https://" + name + "/") == name]


def next_offset(store, topic):
    """成功取得搜尋回應才推進關鍵詞。首輪失敗不會取代上一批快照。"""
    check_topic(topic)
    row = store.conn.execute("""SELECT MAX(position) FROM builder_rounds
        WHERE topic=? AND status!='failed'""", (topic,)).fetchone()
    return row[0] if row[0] is not None else 0


def _exclude(previous, unique, discovery):
    # Tavily 上限 150 個，保留內建排除名單與同批遇過的來源。
    names = dict.fromkeys(sorted(KNOWN))
    names.update(dict.fromkeys(discovery.providers))
    names.update(dict.fromkeys(unique))
    names.update(dict.fromkeys(previous))
    return list(names)[:150]


def _collect(unique, discovery, rows, key):
    usable = 0
    for item in rows:
        row = _candidate(item, key)
        if not row:
            continue
        usable += 1
        discovery.add(row, item, key)
        if isinstance(discovery, tuple(_TAG_SCANS.values())):
            # 未入選來源只計算去重數，不保留其原始網址、標題與內文。
            unique.setdefault(row["domain"], dict(domain=row["domain"], title="", url="", score=None, mentions=set()))
            continue
        # 不同輪的同站文件可以互補，但同一個來源網域只顯示一筆。
        saved = unique.setdefault(row["domain"], dict(row, mentions=set()))
        matches = mentioned(row["title"]) | mentioned(item.get("content"))
        platform = identify(row["url"])
        if platform:
            matches.add(platform)
        saved["mentions"].update(matches)
    return usable


def _followup(query):
    if "bio" in query or "profile" in query or "個人簡介" in query:
        return "Create a public profile link in bio page yourname username example share your page sign up free"
    if "blog" in query or "newsletter" in query or "部落格" in query:
        return "Publish posts create your own blog newsletter yourname free subdomain website address sign up start writing"
    if "portfolio" in query or "作品集" in query:
        return "Create a public portfolio website free URL yourname example publish your portfolio get started sign up"
    return ("Create and publish a public website with a free subdomain example yourname "
            "get started sign up 公開建頁 免費子網域 網址範例")


def search(cfg, topic, previous=(), *, keyless=False, once=None, rounds=1, offset=0):
    check_topic(topic)
    rounds = round_count(rounds)
    if once is not None:
        if keyless:
            raise ValueError("請選擇一種 Tavily 連線方式。")
        tavily_grant.validate(once)
        key = once
    else:
        key = None if keyless else tavily_grant.key(cfg)
    if not keyless and not key:
        raise ValueError("請先在「Tavily 連線」設定金鑰，或僅供本次搜尋使用。搜尋平台不需要 SerpAPI。")
    discovery = _TAG_SCANS.get(topic, Discovery)()
    unique, checked, reports = {}, set(), []
    for index, query in enumerate(rotation(topic, offset, rounds), 1):
        report = dict(number=index, query=query, results=0, added=0, supplement=False, status="ok")
        reports.append(report)
        discovery.requests += 1
        try:
            if topic == CATALOG:
                # 每輪只送一次目錄查詢，跳過已找到的目錄，不向候選站發出請求。
                skip = [d for d, accepted in discovery.providers.items() if accepted]
                rows = _query(key, query, exclude_domains=list(dict.fromkeys([*skip, *previous]))[:150])
            elif topic in (AUTHORS, TAGS, SITEWIDE):
                # 只找官方文件。各輪文件可能互補，不排除同一平台的另一份說明。
                rows = _query(key, query, exclude_domains=list(previous)[:150])
            else:
                rows = _query(key, query, exclude_domains=_exclude(previous, unique, discovery))
        except ValueError:
            if not unique:
                raise
            report["status"] = "failed"
            discovery.partial = True
            break
        before = len(unique)
        usable = _collect(unique, discovery, rows, key)
        report.update(results=len(rows), added=len(unique) - before)
        if not usable:
            report["status"] = "empty"
            continue
        if topic in _TAG_MODULES:
            continue

        # 本機榜單只幫忙決定補查順序，入選時仍須核實作品網域的排名。
        hosts = {ev.domain or ev.provider for ev in discovery.providers.values()
                 if ev.provider not in checked and ev.can_supplement()}
        if not hosts:
            continue
        ranks = host_reference.lookup(cfg, hosts)["ranks"] if len(hosts) > 6 else {}
        pending = discovery.supplement(checked, ranks)
        checked.update(pending)
        report["supplement"] = True
        discovery.requests += 1
        try:
            extra = _query(key, _followup(query), include_domains=pending)
        except ValueError:
            report["status"] = "partial"
            discovery.partial = True
            break
        for item in extra:
            row = _candidate(item, key)
            if row:
                discovery.add(row, item, key, allowed=pending)
    if not unique:
        raise ValueError("本次沒有可用的公開搜尋來源，已保留上次結果。請改選搜尋主題。")
    rows = [dict(item, mentions=sorted(item["mentions"])) for item in unique.values()]
    return SearchBatch(rows, discovery, reports, rounds, offset)


def recent(store, topic):
    check_topic(topic)
    now = datetime.now()
    return store.conn.execute("""SELECT 1 FROM builder_search
        WHERE topic=? AND fetched_at BETWEEN ? AND ? LIMIT 1""", (
        topic, (now - timedelta(minutes=5)).isoformat(timespec="seconds"),
        now.isoformat(timespec="seconds"))).fetchone() is not None


def save(store, topic, rows):
    check_topic(topic)
    scan = None
    batch = rows if isinstance(rows, SearchBatch) else None
    if batch:
        scan, rows = rows.discovery, rows.rows
    if not rows:
        raise ValueError(_ERROR)
    fetched = datetime.now().isoformat(timespec="seconds")
    with store.conn:
        store.conn.execute("UPDATE builder_finds SET current=0 WHERE topic=?", (topic,))
        store.conn.execute("DELETE FROM builder_scan_reports WHERE topic=?", (topic,))
        if scan:
            store.conn.execute("INSERT INTO builder_scan_reports VALUES(?,?,?,?)",
                               (topic, scan.requests, int(scan.partial), len(scan.providers)))
            store.conn.executemany("""INSERT INTO builder_rounds
                (topic,number,planned,position,query,results,added,supplement,status)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                [(topic, r["number"], batch.planned, batch.offset + r["number"], r["query"],
                  r["results"], r["added"], int(r["supplement"]), r["status"]) for r in batch.rounds])
            if topic in _TAG_MODULES:
                scan.save(store.conn, fetched)
            else:
                _save_builders(store.conn, topic, scan, fetched)
        store.conn.execute("DELETE FROM builder_search WHERE topic=?", (topic,))
        store.conn.executemany("""INSERT INTO builder_search(topic,domain,title,url,score,fetched_at)
            VALUES(?,?,?,?,?,?)""", [(topic, x["domain"], x["title"], x["url"], x["score"], fetched) for x in rows])
        if topic == AUTHORS and isinstance(scan, tag_editors.TagEditors):
            scan.match_references(store.conn)
        store.conn.executemany("INSERT INTO builder_mentions(topic,domain,service) VALUES(?,?,?)",
                               [(topic, row["domain"], key) for row in rows
                                for key in row.get("mentions", ()) if key in ENTRIES])


def _save_builders(conn, topic, scan, fetched):
    for ev in scan.providers.values():
        if ev.blocked:
            conn.execute("DELETE FROM builder_finds WHERE topic=? AND provider=?", (topic, ev.provider))
        elif ev.complete():
            conn.execute("""INSERT OR REPLACE INTO builder_finds
                (topic,provider,domain,creation,public,hosting,entry_doc,entry,action,fetched_at,current)
                VALUES(?,?,?,?,?,?,?,?,?,?,1)""",
                (topic, ev.provider, ev.domain, ev.creation, ev.public, ev.hosting,
                 ev.entry_doc, ev.entry, ev.action, fetched))


def overview(cfg, store, topic="", top=DEFAULT_TOP):
    top = rank_limit(top)
    if not topic:
        last = store.conn.execute("SELECT topic FROM builder_search ORDER BY fetched_at DESC,rowid DESC LIMIT 1").fetchone()
        topic = last["topic"] if last else "zh"
    check_topic(topic)
    rows = store.conn.execute("SELECT * FROM builder_search WHERE topic=? ORDER BY rowid", (topic,)).fetchall()
    statistics = store.conn.execute("SELECT requests,partial,reviewed FROM builder_scan_reports WHERE topic=?",
                                    (topic,)).fetchone()
    scan = dict(statistics) if statistics else dict(requests=0, partial=0, reviewed=0)
    rounds = [dict(r, supplement=bool(r["supplement"])) for r in store.conn.execute(
        """SELECT number,query,results,added,supplement,status,planned FROM builder_rounds
           WHERE topic=? ORDER BY number""", (topic,))]
    planned = rounds[0]["planned"] if rounds else int(bool(rows))
    for r in rounds:
        del r["planned"]
    if topic in _TAG_MODULES:
        module = _TAG_MODULES[topic]
        platforms = {s["id"]: s for s in module.sites(store.conn)}
        unseen = []
    else:
        platforms, unseen = _builders(store, topic, rows)
    sites = [*platforms.values(), *unseen]
    ref = host_reference.lookup(cfg, {s["domain"] for s in sites})
    for item in sites:
        item.update(ref["ranks"].get(item["domain"], {"rank": None, "subnets": None}))
    for site in platforms.values():
        if site["restriction"]:
            reason = site["restriction"]
        elif not site["rank"]:
            reason = {TAGS: "缺少此平台主網域的外鏈資料。", CATALOG: "缺少此目錄網域的外鏈資料。",
                      SITEWIDE: "缺少此平台主網域的外鏈資料。", AUTHORS: "缺少此寫作平台主網域的外鏈資料。"}.get(
                topic, "缺少此託管網域的外鏈資料。")
        elif site["rank"] > top:
            reason = f"外鏈排名未進前 {top:,} 名。"
        else:
            reason = ""
        site.update(qualified=not reason, reason=reason)
    unseen.sort(key=lambda r: r["rank"] or 1000001)
    ordered = sorted(platforms.values(), key=lambda r: (r["rank"] or 1000001, r["name"]))
    discoveries = [s for s in ordered if s.get("current")]
    history = [s for s in ordered if s.get("current") is False]
    matches = [s for s in ordered if s["source"] and s.get("current", True)]
    other = [s for s in ordered if not s["source"]]
    pool = matches if rows else other
    result = dict(topic=topic, updated=rows[0]["fetched_at"] if rows else "", sources=len(rows),
                matches=matches, candidates=unseen, other=other, top=top, scan=scan, rounds=rounds, planned=planned,
                new_platforms=[s for s in discoveries if s["qualified"]], history=history,
                shortlist_origin="tavily" if rows or topic in _TAG_MODULES else "catalog",
                shortlist=[s for s in pool if s["qualified"]],
                reference=dict(updated=ref["updated"], name="Majestic Million", url=SOURCE, license=LICENSE))
    if topic == SITEWIDE:
        result["retained"] = sitewide_tags.retained()
    return result


def _builders(store, topic, rows):
    platforms = {}
    for key, entry in ENTRIES.items():
        site = SERVICES[key]
        platforms[key] = dict(id=key, name=site.name, domain=site.host.split("/")[0], guide=site.guide,
                              entry=entry.url, action=entry.action, step=entry.step, policy=entry.policy,
                              restriction=entry.restriction, source=None, evidence="catalog")
    hints = {}
    for domain, service in store.conn.execute("SELECT domain,service FROM builder_mentions WHERE topic=?", (topic,)):
        hints.setdefault(domain, set()).add(service)
    unseen = []
    for row in rows:
        source = dict(row)
        service = identify(row["url"])
        if service not in platforms:
            unseen.append(source)
        elif platforms[service]["evidence"] != "domain":
            platforms[service].update(source=source, evidence="domain")
        # 既有搜尋快照可由標題辨認。第三方介紹只用來找到清單內的平台，不能替它提供入口或排名。
        for key in hints.get(row["domain"], set()) | mentioned(row["title"]):
            if key in platforms and not platforms[key]["source"]:
                platforms[key].update(source=source, evidence="mention")
    found = {}
    # 跨主題頁也收錄先前各主題找到的入口，但清楚分開本批與歷史結果。
    for row in store.conn.execute("""SELECT * FROM builder_finds WHERE topic=? OR ?
            ORDER BY (topic=? AND current=1) DESC, fetched_at DESC""", (topic, topic == MIXED, topic)):
        if row["provider"] in found:
            continue
        info = site_info(row)
        if info:
            info["current"] = info["current"] and row["topic"] == topic
            found[row["provider"]] = info
    # 排名只查文件列出的作品網域。未出現在本次搜尋的舊發現保留在獨立區塊。
    unseen = [r for r in unseen if publisher(r["url"]) not in found]
    platforms.update({s["id"]: s for s in found.values()})
    return platforms, unseen
