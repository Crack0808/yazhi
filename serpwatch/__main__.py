from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from datetime import datetime, timedelta

from .analyze import analyze_client, analyze_keyword
from .notify import LEVEL_META, build_message, send
from .cases import Cases
from .classify import normalize_url
from .config import LABELS, Config, ConfigChangedError, active_keywords, load_env
from .providers import DemoProvider, SerpApiProvider
from .report import generate_reports
from .store import Store


def _store(cfg: Config) -> Store:
    return Store(cfg.resolve(cfg.settings["db"]))


def _print_alerts(analyses) -> None:
    for a in analyses:
        s, tl = a["stats"], a["target_label"]
        print(f"  「{a['keyword']}」{tl}負面 {s['neg_in_target']}・可控 {s['ctrl_in_target']}/{a['target']}・"
              f"最高負面 {('#' + str(s['first_negative'])) if s['first_negative'] else '無'}・"
              f"特殊區塊／搜尋建議負面 {s['neg_blocks']}")
        for al in a["alerts"]:
            icon, word = LEVEL_META[al["level"]]
            print(f"    {icon} {word}｜{al['text']}｜{al['move']}｜{al['title']}")


def _notify(cfg: Config, client, analyses, report_path) -> None:
    webhook = os.environ.get("NOTIFY_WEBHOOK", "")
    if not webhook:
        return
    text = build_message(client, analyses, list(cfg.settings["notify_levels"]), str(report_path))
    if not text:
        return
    alerts = [dict(al, keyword=a["keyword"]) for a in analyses for al in a["alerts"]]
    try:
        send(webhook, cfg.settings["notify_format"], text, alerts)
        print("  已推送通知")
    except Exception as e:  # 通知失敗不影響監控
        print(f"  ✗ 通知推送失敗：{e}", file=sys.stderr)


def cmd_fetch(cfg: Config, args) -> None:
    requested = args.keyword.strip() if args.keyword is not None else None
    if requested == "":
        raise SystemExit("--keyword 不能為空白。")
    provider = None
    store = _store(cfg)
    now = datetime.now().isoformat(timespec="seconds")
    failed = 0
    out_dir = cfg.resolve(cfg.settings["report_dir"])
    fetched = []
    for client in cfg.select(args.client):
        monitored = active_keywords(client)
        keywords = [requested] if requested else monitored
        print(f"■ {client['name']}")
        if not keywords:
            print("  未設定監控關鍵字，略過抓取。")
            continue
        if provider is None:
            from .search_grant import key
            load_env()
            try:
                provider = SerpApiProvider(key(cfg), cfg.settings)
            except ValueError as exc:
                raise SystemExit(str(exc)) from None
        temporary = requested is not None and requested not in monitored
        if temporary:
            print("  臨時查詢，僅儲存快照並在終端機顯示，不加入監控。")
        analyses = []
        for kw in keywords:
            try:
                page = provider.search(kw)
            except Exception as e:  # 單一關鍵字失敗不影響其他
                failed += 1
                print(f"  ✗ 「{kw}」抓取失敗：{e}", file=sys.stderr)
                continue
            store.save_run(client["id"], kw, page, provider.name, now)
            print(f"  ✓ 「{kw}」{len(page.results)} 筆自然結果、{len(page.blocks)} 個特殊區塊項目")
            analysis = analyze_keyword(store, cfg, client, kw)
            if analysis:
                analyses.append(analysis)
        for w in provider.warnings:
            print(f"  ! {w}", file=sys.stderr)
        provider.warnings.clear()
        _print_alerts(analyses)
        if analyses and not temporary:
            fetched.append((client, analyses))
    if not requested or fetched:
        st = Cases(store).sync(store, cfg)
        print(f"處置案件：新增 {st['created']}、離開監控範圍 {st['left_serp']}、重新出現 {st['returned']}")
        if not args.no_report:
            cmd_report(cfg, args, open_browser=False)
    for client, analyses in fetched:
        _notify(cfg, client, analyses, out_dir / f"{client['id']}.html")
    if failed:
        sys.exit(1)


def cmd_report(cfg: Config, args, open_browser: bool = None) -> None:
    target = generate_reports(cfg, _store(cfg), args.client)
    print(f"報告：{target}")
    if open_browser if open_browser is not None else getattr(args, "open", False):
        webbrowser.open(target.as_uri())


def cmd_status(cfg: Config, args) -> None:
    store = _store(cfg)
    for client in cfg.select(args.client):
        print(f"■ {client['name']}")
        _print_alerts(analyze_client(store, cfg, client))


def cmd_label(cfg: Config, args) -> None:
    client = cfg.client(args.client)
    key = normalize_url(args.url)
    removed = [u for u in client["labels"] if normalize_url(u) == key]
    for u in removed:
        del client["labels"][u]
    # 即使人工指定的值也是 owned，之後取消任務也不能撤銷這筆標記。
    if "task_owned_urls" in client:
        client["task_owned_urls"] = [u for u in client["task_owned_urls"] if normalize_url(u) != key]
        if not client["task_owned_urls"]:
            del client["task_owned_urls"]
    if args.label == "clear":
        message = f"已清除 {len(removed)} 筆人工標記"
    else:
        client["labels"][args.url] = args.label
        message = f"已標記為 {args.label}：{args.url}"
    try:
        cfg.save()
    except ConfigChangedError as e:
        raise SystemExit(str(e)) from e
    print(message)


def cmd_demo(cfg: Config, args) -> None:
    client = cfg.client(args.client)
    keywords = active_keywords(client)
    if not keywords:
        raise SystemExit("未設定監控關鍵字，無法建立示範資料。")
    store = _store(cfg)
    store.delete_client(client["id"])
    days = args.days
    start = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    for d in range(days):
        provider = DemoProvider(client, d, days, cfg.depth)
        ts = (start + timedelta(days=d)).isoformat(timespec="seconds")
        for kw in keywords:
            store.save_run(client["id"], kw, provider.search(kw), provider.name, ts)
    print(f"已寫入 {days} 天示範資料（客戶：{client['id']}）")
    cases = Cases(store)
    with store.conn:
        store.conn.execute("DELETE FROM cases WHERE client_id = ?", (client["id"],))
    st = cases.sync(store, cfg)
    print(f"處置案件：新增 {st['created']} 件")
    _print_alerts(analyze_client(store, cfg, client))
    args.client = client["id"]
    cmd_report(cfg, args)


def cmd_serve(cfg: Config, args) -> None:
    from .web import serve

    port = args.port or int(cfg.settings.get("workbench_port", 8765))
    serve(cfg, port)


def cmd_init_admin(cfg: Config, args) -> None:
    from getpass import getpass
    from .login import WorkbenchAuth

    auth = WorkbenchAuth(cfg)
    if auth.initialized():
        raise SystemExit("工作台已設定超級管理員。")
    name = input("超級管理員帳號：")
    password = getpass("初始密碼：")
    if password != getpass("再次輸入密碼："):
        raise SystemExit("兩次輸入的密碼不同。")
    try:
        auth.initialize(name, password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("已建立超級管理員，請首次登入並綁定 Authenticator。")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="serpwatch", description="品牌關鍵字 Google 排名監控")
    p.add_argument("--config", default="clients.json", help="設定檔路徑（預設 clients.json）")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="抓取最新排名並產生報告")
    f.add_argument("--client")
    f.add_argument("--keyword", help="只抓指定關鍵字，未列入監控的關鍵字僅做臨時查詢")
    f.add_argument("--no-report", action="store_true")
    f.set_defaults(func=cmd_fetch)

    r = sub.add_parser("report", help="用已存資料重新產生報告")
    r.add_argument("--client")
    r.add_argument("--open", action="store_true", help="產生後用瀏覽器開啟")
    r.set_defaults(func=cmd_report)

    s = sub.add_parser("status", help="在終端機顯示摘要與提醒")
    s.add_argument("--client")
    s.set_defaults(func=cmd_status)

    lb = sub.add_parser("label", help="人工標記某個網址（會覆蓋自動判定）")
    lb.add_argument("--client", required=True)
    lb.add_argument("url")
    lb.add_argument("label", choices=list(LABELS) + ["clear"])
    lb.set_defaults(func=cmd_label)

    d = sub.add_parser("demo", help="寫入離線示範資料（不耗 API 額度）")
    d.add_argument("--client", default="demo")
    d.add_argument("--days", type=int, default=14)
    d.add_argument("--open", action="store_true")
    d.set_defaults(func=cmd_demo)

    from .host_search import command as find_hosts
    from .host_tavily import DEFAULT_TOP, RANK_LIMITS, ROUND_OPTIONS, TOPICS
    hosts = sub.add_parser("hosts", help="找自助建頁平台、文章編輯器、全站公開標籤、標籤目錄、官方說明或比對自然搜尋表現")
    hosts.add_argument("--client", required=True)
    hosts.add_argument("--keyword", help="限監控中的單一關鍵字，預設全部")
    hosts.add_argument("--days", type=int, choices=(3, 7, 30), default=7)
    hosts.add_argument("--discover", action="store_true", help="更新 Wikidata 待確認建站工具目錄")
    hosts.add_argument("--tavily", nargs="?", const="zh", choices=tuple(TOPICS),
                       help="預設搜尋中文建站平台，mixed 跨建站主題搜尋，catalog 找公開標籤或主題目錄首頁，"
                            "authors 找可為自己的部落格文章新增標籤並自動產生公開標籤頁的編輯器，"
                            "sitewide 找官方文件確認可為自己的公開作品加上相關標籤，且全站公開標籤頁會彙整不同作者作品的平台，"
                            "tags 找官方標籤功能說明")
    hosts.add_argument("--rounds", type=int, choices=ROUND_OPTIONS,
                       help="搭配 --tavily 自動換詞，預設 1 輪。catalog、authors、sitewide 與 tags 每輪最多 1 次 Basic 請求，建站主題含補查最多 2 次")
    hosts.add_argument("--majestic", action="store_true", help="更新 Majestic Million 網域參考資料，約 80 MB")
    hosts.add_argument("--keyless", action="store_true", help="搭配 --tavily 使用 Tavily 官方免金鑰模式，受用量限制")
    hosts.add_argument("--top", type=int, choices=RANK_LIMITS, default=DEFAULT_TOP,
                       help="Majestic Million 外鏈排名上限，預設前 10000 名。catalog 比對目錄所在網域，"
                            "authors、sitewide 與 tags 比對平台主網域，建頁服務比對作品託管網域")
    hosts.add_argument("--refresh", action="store_true", help="透過 SerpAPI 抓取監控關鍵字，會使用額度")
    hosts.add_argument("--json", action="store_true", help="輸出 JSON 供其他腳本讀取")
    hosts.set_defaults(func=find_hosts)

    from .domain_watch import command as scan_domains, SUFFIXES
    scan = sub.add_parser("domains", help="查詢網域到期狀態或重新執行客戶的掃描條件")
    scan.add_argument("--client", required=True)
    source = scan.add_mutually_exclusive_group()
    source.add_argument("--file", help="匯入 UTF-8 網域清單並只掃描這些網域")
    source.add_argument("--discover", action="store_true", help="儲存搜尋條件並掃描到期拍賣和固定追蹤清單")
    scan.add_argument("--terms", default="", help="網域片段，以逗號分隔")
    scan.add_argument("--suffix", choices=list(SUFFIXES), default="priority")
    scan.set_defaults(func=scan_domains)

    sub.add_parser("init-admin", help="首次設定工作台超級管理員").set_defaults(func=cmd_init_admin)
    w = sub.add_parser("serve", help="開啟處置工作台（本機網頁）")
    w.add_argument("--port", type=int)
    w.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    args.func(Config(args.config), args)


if __name__ == "__main__":
    main()
