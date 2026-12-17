"""只從客戶已連結的 WordPress 站址產生後台連結。"""
import sqlite3

from .domain_wp import normalize_site


def sites(conn: sqlite3.Connection, cid: str) -> list[dict[str, str]]:
    # 單獨使用 Store 時尚未建立內容管理資料表。
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='content_sites'"
    ).fetchone():
        return []

    result = []
    rows = conn.execute(
        "SELECT site FROM main.content_sites WHERE client_id=? AND connected=1 ORDER BY site", (cid,)
    )
    for (site,) in rows:
        try:
            # 連結網站時即已正規化，不替異常紀錄推測後台位置。
            if normalize_site(site) != site:
                continue
        except ValueError:
            continue
        result.append({
            "name": site.removeprefix("https://"),
            "site": site,
            "editor": site + "/wp-admin/post-new.php",
            "manage": site + "/wp-admin/edit-tags.php?taxonomy=post_tag",
        })
    return result
