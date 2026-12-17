"""查詢建頁平台、文章編輯器、公開標籤目錄與官方說明。僅在明確要求時更新公開資料或使用 Tavily、SerpAPI 額度。"""
import json
import sqlite3
import sys
from datetime import datetime, timedelta

from . import host_directory, host_reference, host_tavily, search_grant
from .hosts import SERVICES, report, selection
from .providers import SerpApiProvider
from .store import Store


_TAG_RESULTS = {
    host_tavily.CATALOG: ("目錄", "本批未找到列出多個可瀏覽標籤或主題的公開目錄首頁。"),
    host_tavily.AUTHORS: ("文章編輯器入口", "本批未找到由官方文件確認可為自己的部落格文章新增標籤並自動產生公開標籤頁的編輯器入口。"),
    host_tavily.SITEWIDE: ("全站公開標籤平台", "本批未找到同時說明如何為自己的公開作品加標籤，以及全站標籤頁如何彙整不同作者作品的官方文件。"),
    host_tavily.TAGS: ("官方說明", "本批未找到同時說明如何為自己的作品加標籤及如何彙整公開內容的官方文件。"),
}


def directory(store):
    rows = store.conn.execute("SELECT * FROM builder_directory ORDER BY name COLLATE NOCASE,id").fetchall()
    known = {s.company for s in SERVICES.values()} | {s.host for s in SERVICES.values()}
    known.update(("carrd.com", "notion.so", "blogger.googleblog.com"))
    names = {s.name.casefold() for s in SERVICES.values()}
    return dict(updated=rows[0]["fetched_at"] if rows else "",
                tools=[dict(row) for row in rows if row["domain"] not in known and row["name"].casefold() not in names])


def save_directory(store, items):
    """完整取得替代內容後才更新，網路或寫入失敗保留舊資料。"""
    if not items:
        raise ValueError("本次未取得公開目錄，已保留上次結果。")
    now = datetime.now().isoformat(timespec="seconds")
    with store.conn:
        store.conn.execute("DELETE FROM builder_directory")
        store.conn.executemany("INSERT INTO builder_directory(id,name,domain,fetched_at) VALUES(?,?,?,?)",
                               [(r["id"], r["name"], r["domain"], now) for r in items])


def recent(store, cid, term):
    now = datetime.now()
    return store.conn.execute("""SELECT 1 FROM runs WHERE client_id=? AND keyword=? AND provider='serpapi'
                               AND fetched_at BETWEEN ? AND ? LIMIT 1""",
                              (cid, term, (now-timedelta(minutes=5)).isoformat(timespec="seconds"),
                               now.isoformat(timespec="seconds"))).fetchone() is not None


def search(cfg, term):
    key = search_grant.key(cfg)
    if not key:
        raise ValueError("請先在工作台連結 SerpAPI，或直接使用已有的搜尋快照。")
    if key.lower().startswith("tvly-"):
        raise ValueError("這是 Tavily 金鑰，請改用 SerpAPI 的金鑰。")
    try:
        provider = SerpApiProvider(key, cfg.settings)
        provider.retries = 1
        page = provider.search(term)
        if not page.results:
            raise ValueError
        return page
    except Exception:
        # 不將請求網址、金鑰、上游回覆或錯誤詳情傳至頁面。
        raise ValueError("未取得可用的自然搜尋結果。請核對 SerpAPI 授權、額度及網路，原有快照已保留。") from None


def store_search(store, cid, term, page):
    try:
        store.save_run(cid, term, page, "serpapi", datetime.now().isoformat(timespec="seconds"))
    except (ValueError, TypeError, AttributeError, sqlite3.Error, OverflowError):
        raise ValueError("無法儲存這次的搜尋結果，原有快照已保留。") from None


def _print_rounds(discovery):
    if not discovery["rounds"]:
        return
    labels = {"empty": "無可用來源", "failed": "搜尋失敗", "partial": "補查未完成"}
    print(f"搜尋快照 {discovery['updated']} · 預計 {discovery['planned']} 輪")
    for item in discovery["rounds"]:
        status = labels.get(item["status"], "含補查" if item["supplement"] else "完成")
        stats = (f"主查 {item['results']} 筆 · 新增 {item['added']} 個來源網域 · "
                 if item["status"] != "failed" else "")
        print(f"第 {item['number']} 輪 · {status} · {stats}{item['query']}")


def _print_author(site, *, sitewide):
    if sitewide:
        source = "官方資料配對" if site["evidence"] == "official_match" else "文件自動辨識"
        print(f"  {source}" if site["entry"] else f"  {source} · 僅有官方說明")
    if site["entry"]:
        print(f"  {site['action']}  {site['entry']}")
    print(f"  {site['step']}")
    guides = {}
    fields = (("guide", "加標籤"), ("archive", "跨作者標籤頁")) if sitewide else (
        ("guide", "新增標籤"), ("archive", "公開標籤頁"), ("editor_guide", "編輯器入口"))
    for key, label in fields:
        guides.setdefault(site[key], []).append(label)
    for url, labels in guides.items():
        print(f"  官方說明（{'、'.join(labels)}）  {url}")


def _print_retained(sites):
    if not sites:
        return
    print("\n唯讀參考（不計入搜尋結果）")
    for site in sites:
        print(f"{site['name']} · {site['action']}  {site['entry']}")
        print(f"  {site['step']}")
        if site["guide"] and site["guide"] != site["entry"]:
            print(f"  官方說明  {site['guide']}")


def _print_tags(discovery):
    catalog = discovery["topic"] == host_tavily.CATALOG
    topic = host_tavily.TOPICS[discovery["topic"]][0]
    item, empty = _TAG_RESULTS[discovery["topic"]]
    print(f"{topic} · Tavily 快照含 {discovery['sources']} 個來源網域"
          f" · 本批 Basic 請求 {discovery['scan']['requests']} 次")
    if not discovery["updated"]:
        print(f"尚無{topic}快照。")
        return
    _print_rounds(discovery)
    if discovery["scan"]["partial"]:
        print("部分搜尋未完成，已保留取得的結果。")
    domain = "目錄所在網域" if catalog else "平台主網域"
    print(f"{domain}外鏈排名前 {discovery['top']:,} 名 · 本批符合門檻的{item} {len(discovery['shortlist'])} 筆")
    print(f"Majestic Million 衡量{domain}的外鏈情況，無法推算標籤頁的搜尋排名。")
    if not discovery["matches"]:
        print(empty)
    if not discovery["reference"]["updated"]:
        print("尚無外鏈資料，可用 --majestic 更新榜單。")
    below = [site for site in discovery["matches"] if not site["qualified"]]
    for title, sites in (("本批符合門檻", discovery["shortlist"]), ("本批未達門檻或缺少外鏈資料", below),
                         (f"先前找到的{item}", discovery["history"])):
        if not sites:
            continue
        print(f"\n{title} · {len(sites)} 筆")
        for site in sites:
            platform = site["domain"] if site["name"] == site["domain"] else f"{site['name']}（{site['domain']}）"
            print(f"{platform} · 外鏈排名 {site['rank'] or '—'} · 引用子網數 {site['subnets'] or '—'} · 辨識於 {site['seen']}")
            if site["reason"]:
                print(f"  {site['reason']}")
            if catalog:
                kind = {"tags": "公開標籤目錄", "topics": "公開主題目錄"}[site["kind"]]
                print(f"  {kind} · {site['title']}")
                print(f"  {site['entry']}")
                continue
            if discovery["topic"] in (host_tavily.AUTHORS, host_tavily.SITEWIDE):
                _print_author(site, sitewide=discovery["topic"] == host_tavily.SITEWIDE)
                continue
            print(f"  {site['step']}")
            if site["entry"] == site["guide"]:
                print(f"  官方操作與公開彙整說明  {site['entry']}")
            else:
                print(f"  官方操作說明  {site['entry']}")
                print(f"  公開彙整說明  {site['guide']}")


def _print(result, *, rankings=True, tools=True):
    discovery = result["tavily"]
    if discovery["topic"] in _TAG_RESULTS:
        _print_tags(discovery)
        if discovery["topic"] == host_tavily.SITEWIDE:
            _print_retained(discovery["retained"])
    elif discovery["updated"] or discovery["reference"]["updated"]:
        print(f"公開建頁平台 · {host_tavily.TOPICS[discovery['topic']][0]} · Tavily 來源 {discovery['sources']} 筆")
        origin = "Tavily 搜尋" if discovery["updated"] else "內建平台"
        if discovery["scan"]["requests"]:
            print(f"自動發現符合門檻的新平台 {len(discovery['new_platforms'])} 個 · Tavily 請求 {discovery['scan']['requests']} 次")
            _print_rounds(discovery)
            if discovery["scan"]["partial"]:
                print("部分搜尋或補查未完成，已保留取得的結果。")
        print(f"{origin} · 外鏈排名前 {discovery['top']:,} 名 · 符合條件的建頁入口 {len(discovery['shortlist'])} 個")
        print("平台\t託管網域\t外鏈排名\t引用子網數\t建頁入口\t下一步\t官方說明")
        for site in sorted(discovery["shortlist"], key=lambda row: row["evidence"] != "discovered"):
            prefix = "新平台 " if site["evidence"] == "discovered" else "內建 "
            print(f"{prefix}{site['name']}\t{site['domain']}\t{site['rank']}\t{site['subnets']}\t{site['entry']}\t{site['step']}\t{site['guide']}")
        if discovery["candidates"]:
            print("待核實的來源網域\t來源外鏈排名\t引用子網數\t相關性\t標題\t網址")
        for row in discovery["candidates"]:
            score = "—" if row["score"] is None else f"{row['score']:.2f}"
            print(f"{row['domain']}\t{row['rank'] or '—'}\t{row['subnets'] or '—'}\t{score}\t{row['title']}\t{row['url']}")
    if discovery["reference"]["updated"]:
        print(f"外鏈資料節錄自 Majestic Million {host_tavily.SOURCE} · CC BY 3.0 {host_tavily.LICENSE}")
    if rankings:
        print(f"建頁平台 · {result['keyword'] or '全部監控關鍵字'} · 最近 {result['days']} 天 · {result['snapshots']} 次真實快照")
        print(f"平台\t最新最佳\t期間最佳\t進入前 {result['target']} 名次數\t官方建頁說明")
        for site in result["platforms"]:
            print(f"{site['name']}\t{site['latest'] or '—'}\t{site['best'] or '—'}\t{site['in_target']}\t{site['guide']}")
        print("— 代表未觀察到名次。平台排名不代表新頁收錄速度或網域權重。")
    if tools and result["directory"]["tools"]:
        print("待核實的建站工具，尚未確認公開發布方式")
        for row in result["directory"]["tools"]:
            print(f"{row['name']}\t{row['domain']}\thttps://www.wikidata.org/wiki/{row['id']}")


def command(cfg, args):
    if args.keyless and not args.tavily:
        raise SystemExit("--keyless 需搭配 --tavily 使用。")
    if args.rounds is not None and not args.tavily:
        raise SystemExit("--rounds 需搭配 --tavily 使用。")
    client = cfg.client(args.client)
    term = (args.keyword or "").strip()
    if args.keyword is not None and not term:
        raise SystemExit("請輸入有效關鍵字。")
    try:
        terms = selection(client, term, args.days)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    store = Store(cfg.resolve(cfg.settings["db"]))
    failures = []
    try:
        if args.majestic:
            try:
                host_reference.update(cfg)
            except ValueError as exc:
                failures.append(str(exc))
        if args.tavily and not host_tavily.recent(store, args.tavily):
            try:
                previous = host_tavily.exclusions(store, args.tavily)
                batch = host_tavily.search(cfg, args.tavily, previous, keyless=args.keyless,
                                           rounds=args.rounds or 1, offset=host_tavily.next_offset(store, args.tavily))
                host_tavily.save(store, args.tavily, batch)
            except ValueError as exc:
                failures.append(str(exc))
        if args.discover:
            try:
                save_directory(store, host_directory.discover())
            except ValueError as exc:
                failures.append(str(exc))
        if args.refresh:
            if not terms:
                failures.append("請先加入監控關鍵字。")
            for item in terms:
                if recent(store, args.client, item):
                    continue
                try:
                    page = search(cfg, item)
                    if cfg.changed_on_disk():
                        raise ValueError("客戶設定已變更，已停止查詢。")
                    store_search(store, args.client, item, page)
                except ValueError as exc:
                    failures.append(str(exc))
                    break
        data = report(store, cfg, client, term, args.days)
        data.update(directory=directory(store), tavily=host_tavily.overview(cfg, store, args.tavily, args.top), errors=failures)
        # 目錄與作者相關查詢保留 JSON 欄位，但不混入建頁說明或待核實的工具。
        if args.tavily in (host_tavily.CATALOG, host_tavily.AUTHORS, host_tavily.SITEWIDE):
            if not args.refresh:
                data["platforms"] = []
            if not args.discover:
                data["directory"]["tools"] = []
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            # 只在明確查標籤時省略其他清單。最近快取是標籤也不影響一般排名查詢。
            tag_search = args.tavily in _TAG_RESULTS
            _print(data, rankings=not tag_search or args.refresh, tools=not tag_search or args.discover)
            for message in failures:
                print(message, file=sys.stderr)
    finally:
        store.conn.close()
    if failures:
        raise SystemExit(1)

