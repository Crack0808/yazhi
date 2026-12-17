from __future__ import annotations

import json
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

FEATURE_KEYS = (
    "knowledge_graph",
    "answer_box",
    "top_stories",
    "inline_videos",
    "discussions_and_forums",
    "related_questions",
    "local_results",
    "inline_images",
)

# 會記錄內容的 SERP 區塊
BLOCK_NAMES = {
    "answer_box": "精選摘要",
    "top_stories": "熱門新聞",
    "inline_videos": "影片",
    "discussions": "討論和論壇",
    "related_questions": "其他人也問了",
    "local_results": "地圖商家",
    "related_searches": "相關搜尋",
    "autocomplete": "搜尋建議",
}
TEXT_BLOCKS = ("related_searches", "autocomplete")


@dataclass
class SerpResult:
    rank: int
    url: str
    title: str
    snippet: str


@dataclass
class SerpBlock:
    block: str
    position: int
    title: str
    url: str = ""
    snippet: str = ""
    rating: Optional[float] = None


@dataclass
class SerpPage:
    results: List[SerpResult]
    features: List[str] = field(default_factory=list)
    blocks: List[SerpBlock] = field(default_factory=list)


def _text(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("title") or "")
    return str(value or "")


def _items(value: Any) -> List[Any]:
    """SerpAPI 有些區塊是清單，有些是 {分頁名稱: 清單}，統一攤平成清單。"""
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        out: List[Any] = []
        for v in value.values():
            if isinstance(v, list):
                out.extend(v)
        return out
    return []


def parse_blocks(data: Dict[str, Any]) -> List[SerpBlock]:
    blocks: List[SerpBlock] = []

    def add(name: str, items: List[Any], title_key: str = "title", snippet_keys=("snippet", "source")) -> None:
        pos = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            title = _text(item.get(title_key) or item.get("title"))
            url = _text(item.get("link"))
            if not title and not url:
                continue
            snippet = next((_text(item.get(k)) for k in snippet_keys if item.get(k)), "")
            pos += 1
            blocks.append(SerpBlock(name, pos, title, url, snippet))

    ab = data.get("answer_box")
    if isinstance(ab, dict) and (ab.get("snippet") or ab.get("answer")):
        blocks.append(SerpBlock("answer_box", 1, _text(ab.get("title") or ab.get("answer")),
                                _text(ab.get("link")), _text(ab.get("snippet") or ab.get("answer"))))
    add("top_stories", _items(data.get("top_stories")))
    add("inline_videos", _items(data.get("inline_videos")), snippet_keys=("channel", "platform"))
    add("discussions", _items(data.get("discussions_and_forums")))
    add("related_questions", _items(data.get("related_questions")), title_key="question")

    local = data.get("local_results")
    places = local.get("places") if isinstance(local, dict) else local
    for i, p in enumerate(_items(places), 1):
        if not isinstance(p, dict):
            continue
        rating = p.get("rating")
        try:
            rating = float(rating) if rating is not None else None
        except (TypeError, ValueError):
            rating = None
        snippet = f"評分 {rating}（{p.get('reviews', '?')} 則評論）" if rating is not None else ""
        links = p.get("links") if isinstance(p.get("links"), dict) else {}
        blocks.append(SerpBlock("local_results", i, _text(p.get("title")), _text(links.get("website")), snippet, rating))

    pos = 0
    for item in _items(data.get("related_searches")):
        if not isinstance(item, dict):
            continue
        queries = [item.get("query")] + [s.get("name") or s.get("query") for s in item.get("items") or [] if isinstance(s, dict)]
        for q in queries:
            if q:
                pos += 1
                blocks.append(SerpBlock("related_searches", pos, _text(q)))
    return blocks


class SerpApiProvider:
    """透過 SerpAPI 抓 Google 結果。自然結果每 10 筆消耗 1 次額度，搜尋建議每個關鍵字 1 次。"""

    name = "serpapi"
    endpoint = "https://serpapi.com/search.json"
    retries = 3

    def __init__(self, api_key: str, settings: Dict[str, Any]):
        if api_key.strip().lower().startswith("tvly-"):
            raise SystemExit("目前設定的是 Tavily 金鑰。請至 SerpAPI 後台取得正確的金鑰。")
        if not api_key:
            raise SystemExit("缺少 SERPAPI_KEY：請複製 .env.example 為 .env 並填入金鑰。")
        self.api_key = api_key
        self.settings = settings
        self._sleep: Callable[[float], None] = time.sleep
        self.warnings: List[str] = []

    def _get(self, params: Dict[str, Any]) -> Dict[str, Any]:
        url = self.endpoint + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": "serpwatch/0.2"})
        last = ""
        for attempt in range(self.retries):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")
                try:
                    msg = json.loads(body).get("error", body)
                except ValueError:
                    msg = body
                if e.code >= 500 and attempt < self.retries - 1:
                    last = f"HTTP {e.code}"
                    self._sleep(2 * (attempt + 1))
                    continue
                raise RuntimeError(f"SerpAPI HTTP {e.code}: {msg}") from None
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
                last = str(e)
                if attempt < self.retries - 1:
                    self._sleep(2 * (attempt + 1))
                    continue
        raise RuntimeError(f"連線 SerpAPI 失敗（已重試 {self.retries} 次）：{last}")

    def _base(self) -> Dict[str, Any]:
        params = {"gl": self.settings["gl"], "hl": self.settings["hl"], "api_key": self.api_key}
        if self.settings.get("location"):
            params["location"] = self.settings["location"]
        return params

    def search(self, keyword: str) -> SerpPage:
        depth = max(10, int(self.settings["depth"]))
        results: List[SerpResult] = []
        seen = set()
        features: set = set()
        blocks: List[SerpBlock] = []
        for start in range(0, depth, 10):
            params = {**self._base(), "engine": "google", "q": keyword,
                      "google_domain": self.settings["google_domain"], "start": start, "num": 10}
            if self.settings.get("device") in ("mobile", "tablet"):
                params["device"] = self.settings["device"]
            data = self._get(params)
            if "error" in data:
                if "hasn't returned any results" in str(data["error"]):
                    break
                raise RuntimeError(f"SerpAPI：{data['error']}")
            if start == 0:
                features = {k for k in FEATURE_KEYS if data.get(k)}
                blocks = parse_blocks(data)
            organic = data.get("organic_results") or []
            for item in organic:
                link = item.get("link")
                if not link or link in seen:
                    continue
                seen.add(link)
                results.append(SerpResult(len(results) + 1, link, item.get("title", ""), item.get("snippet", "")))
            if not organic or not (data.get("serpapi_pagination") or {}).get("next"):
                break
        if self.settings.get("autocomplete"):
            blocks.extend(self.autocomplete(keyword))
        return SerpPage(results=results[:depth], features=sorted(features), blocks=blocks)

    def autocomplete(self, keyword: str) -> List[SerpBlock]:
        """抓 Google 搜尋建議。失敗時只記警告，不影響排名資料。"""
        try:
            data = self._get({**self._base(), "engine": "google_autocomplete", "q": keyword})
        except RuntimeError as e:
            self.warnings.append(f"「{keyword}」搜尋建議抓取失敗：{e}")
            return []
        values = [_text(s.get("value")) for s in data.get("suggestions") or [] if isinstance(s, dict)]
        return [SerpBlock("autocomplete", i, v) for i, v in enumerate([v for v in values if v], 1)]


# ---------------------------------------------------------------- 示範資料

_DEMO_POOL = [
    # (url 模板, 標題模板, 摘要模板, 基礎分數, 每日趨勢)
    ("https://{own}/", "{name}｜官方網站", "{name} 提供企業雲端與資料服務。", 1.0, 0.0),
    ("https://www.facebook.com/shifantech", "{name} - Facebook", "{name} 官方粉絲專頁，最新消息與活動。", 3.0, 0.0),
    ("https://news.example-daily.tw/2026/11/consumer-1", "{name} 糾紛不斷？消費者投訴退款無門", "多名消費者向消保會投訴 {name} 拒絕退款……", 2.5, 0.05),
    ("https://tw.linkedin.com/company/shifantech", "{name} | LinkedIn", "{name} 在 LinkedIn 上的公司頁面。", 6.0, 0.0),
    ("https://forum.example-talk.tw/p/2311", "{name} 是詐騙嗎？大家有遇過嗎", "最近看到很多人說 {name} 踩雷……", 5.0, -0.25),
    ("https://biz.example-registry.tw/company/12345678", "{name}股份有限公司 - 公司登記資料", "統一編號、代表人、資本額等登記資訊。", 7.0, 0.0),
    ("https://www.youtube.com/@shifantech", "{name} - YouTube", "{name} 官方頻道。", 9.0, -0.15),
    ("https://tech.example-media.tw/award-2026", "{name} 榮獲 2026 年度創新獎", "{name} 以資料平台產品獲得評審肯定……", 12.0, -0.35),
    ("https://news.example-daily.tw/2026/10/fine", "{name} 違反個資法 遭主管機關裁罰 50 萬", "主管機關今日公布裁罰結果……", 8.0, 0.1),
    ("https://jobs.example-hr.tw/company/shifan", "{name} 公司評價 - 員工心得", "員工分享面試與工作經驗。", 10.0, 0.0),
    ("https://blog.example-notes.tw/review-shifan", "{name} 使用心得：三個月後的真實評價", "整理導入 {name} 的優缺點……", 13.0, 0.0),
    ("https://{own}/news/partnership", "{name} 與大型電信業者簽署合作備忘錄", "雙方將共同推動企業數位轉型。", 16.0, -0.2),
    ("https://www.example-ptt.tw/bbs/Tech/M.1700000000.html", "[問題] {name} 客服態度很差", "打了三次客服都沒人處理，有人遇過嗎……", 15.0, 0.0),
    ("https://medium.example.com/@shifan/engineering", "{name} 工程團隊如何打造即時資料管線", "分享 {name} 技術架構演進。", 18.0, -0.1),
    ("https://wiki.example-encyclo.org/shifan", "{name} - 維基百科", "{name}是一家台灣軟體公司……", 20.0, 0.0),
]


class DemoProvider:
    """離線示範資料：同一關鍵字、同一天得到相同結果。
    最後一天會同時出現：衝進第一頁的負面新聞（也上了熱門新聞）、
    第 20 名之後的新負面討論串（提前預警）、含「詐騙」的搜尋建議。
    """

    name = "demo"

    def __init__(self, client: Dict[str, Any], day: int, total_days: int, depth: int = 30):
        self.client = client
        self.day = day
        self.total_days = total_days
        self.depth = max(10, depth)

    def search(self, keyword: str) -> SerpPage:
        own = (self.client.get("owned_domains") or ["example.com"])[0]
        name = self.client.get("name", keyword)
        last = self.total_days - 1
        rng = random.Random(f"{keyword}|{self.day}")
        scored = []
        for i, (url, title, snippet, base, trend) in enumerate(_DEMO_POOL):
            score = base + trend * self.day + rng.gauss(0, 0.8)
            scored.append((score, i, url.format(own=own), title.format(name=name), snippet.format(name=name)))
        if self.day >= last:
            scored.append((28.5, 98, "https://www.example-dcard.tw/f/talk/p/24001",
                           f"{name} 面試被放鴿子 超不推薦", "分享一下這次的面試經驗……"))
            scored.append((4.0, 99, "https://news.example-daily.tw/2026/12/lawsuit",
                           f"{name} 遭前員工起訴 求償千萬", f"前員工指控 {name} 欠薪並提起民事訴訟……"))
        for j in range(max(0, self.depth - len(scored)) + 5):
            scored.append((21 + j + rng.random(), 200 + j, f"https://directory.example-list.tw/item/{j}",
                           f"{keyword} 相關資訊 {j + 1}", "一般目錄頁。"))
        scored.sort()
        results = [SerpResult(rank=k + 1, url=u, title=t, snippet=s)
                   for k, (_, _, u, t, s) in enumerate(scored[: self.depth])]

        blocks = [
            SerpBlock("top_stories", 1, f"{name} 發表新一代資料平台", "https://tech.example-media.tw/launch", "科技新報"),
            SerpBlock("inline_videos", 1, f"{name} 2026 產品發表會", "https://www.youtube.com/watch?v=demo1", name),
            SerpBlock("discussions", 1, f"[問題] {name} 客服態度很差", "https://www.example-ptt.tw/bbs/Tech/M.1700000000.html", "PTT"),
            SerpBlock("related_questions", 1, f"{name} 是做什麼的？", f"https://{own}/about", ""),
            SerpBlock("related_searches", 1, f"{name} 評價"),
            SerpBlock("related_searches", 2, f"{name} ptt"),
            SerpBlock("related_searches", 3, f"{name} 徵才"),
            SerpBlock("autocomplete", 1, f"{name} 評價"),
            SerpBlock("autocomplete", 2, f"{name} 股價"),
        ]
        if self.day >= last:
            blocks[0].position = 2
            blocks.insert(0, SerpBlock("top_stories", 1, f"{name} 遭前員工起訴 求償千萬",
                                       "https://news.example-daily.tw/2026/12/lawsuit", "每日新聞"))
            blocks.append(SerpBlock("autocomplete", 3, f"{name} 詐騙"))
        features = sorted({b.block for b in blocks if b.block not in TEXT_BLOCKS} | {"knowledge_graph"})
        features = ["discussions_and_forums" if f == "discussions" else f for f in features]
        return SerpPage(results=results, features=features, blocks=blocks)
