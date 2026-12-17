"""把搜尋結果分成：owned（客戶可控）/ positive / neutral / negative。

優先順序：人工標記 > 客戶自有網域 > 負面關鍵詞 > 正面關鍵詞 > 預設中性。
規則判斷只是初篩，報告會標出「未審」，建議人工確認後用 `label` 指令固定。
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

from .config import Config


def normalize_url(url: str) -> str:
    p = urlparse(url.strip())
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = p.path.rstrip("/")
    query = f"?{p.query}" if p.query else ""
    return f"{host}{path}{query}"


def _split(norm: str) -> Tuple[str, str]:
    """把正規化網址拆成 (主機, 路徑＋查詢字串)，路徑一律小寫以便比對。"""
    host, _, rest = norm.partition("/")
    if "?" in host:
        host, _, q = host.partition("?")
        rest = "?" + q
    return host, ("/" + rest if rest and not rest.startswith("?") else rest).lower()


def host_matches(host: str, domain: str) -> bool:
    """tw.linkedin.com、m.facebook.com 這類子網域也算同一個網域。"""
    return host == domain or host.endswith("." + domain)


def matches_owned(norm: str, pattern: str) -> bool:
    pat = normalize_url(pattern if "://" in pattern else "https://" + pattern)
    p_host, p_path = _split(pat)
    host, path = _split(norm)
    if not host_matches(host, p_host):
        return False
    if not p_path:
        return True
    return path == p_path or path.startswith(p_path + "/") or path.startswith(p_path + "?")


def _terms(cfg: Config, client: Dict[str, Any], kind: str) -> List[str]:
    if kind == "negative":
        return cfg.negative_terms + client.get("negative_terms", [])
    return cfg.positive_terms + client.get("positive_terms", [])


def classify_text(text: str, client: Dict[str, Any], cfg: Config) -> Tuple[str, str, str]:
    """只看文字（用於相關搜尋、搜尋建議等沒有網址的項目）。負面詞優先，所以「不推薦」不會被「推薦」蓋過。"""
    low = text.lower()
    for term in _terms(cfg, client, "negative"):
        if term.lower() in low:
            return "negative", "rule", term
    for term in _terms(cfg, client, "positive"):
        if term.lower() in low:
            return "positive", "rule", term
    return "neutral", "default", ""


def classify(result: Dict[str, Any], client: Dict[str, Any], cfg: Config) -> Tuple[str, str, str]:
    """回傳 (label, source, reason)。人工標記優先於任務自動產生的可控標記。"""
    norm = normalize_url(result["url"])
    tracked = False
    for url, label in client.get("labels", {}).items():
        if normalize_url(url) != norm:
            continue
        if label == "owned" and url in client.get("task_owned_urls", []):
            tracked = True
        else:
            return label, "manual", "人工標記"
    if tracked:
        return "owned", "task", "壓制任務"
    for pat in client.get("owned_domains", []):
        if matches_owned(norm, pat):
            return "owned", "owned", pat
    return classify_text(f"{result.get('title', '')} {result.get('snippet', '')}", client, cfg)


def classify_block(block: Dict[str, Any], client: Dict[str, Any], cfg: Config) -> Tuple[str, str, str]:
    """SERP 特殊區塊：地圖看評分，有網址的看網址和文字，沒網址的只看文字。"""
    if block["block"] == "local_results":
        rating = block.get("rating")
        if rating is not None and rating < float(cfg.settings["low_rating"]):
            return "negative", "rule", f"評分 {rating}"
        return "neutral", "default", ""
    if block.get("url"):
        return classify(block, client, cfg)
    return classify_text(block.get("title", ""), client, cfg)
