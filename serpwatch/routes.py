"""分流問題、處置路線與建議規則。

規則只做建議，最後由人判斷。所有對外送出的申請都必須如實陳述，並取得客戶授權。
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

# 分流問題：(欄位, 問題, 選項[(值, 文字)])
QUESTIONS: List[Tuple[str, str, List[Tuple[str, str]]]] = [
    ("page_state", "原網頁目前狀態", [
        ("live", "仍在，內容未變"),
        ("changed", "仍在，但負面內容已修改或刪除"),
        ("gone", "已刪除（404／410）"),
        ("unknown", "未確認"),
    ]),
    ("source_type", "來源類型", [
        ("news", "新聞媒體"),
        ("forum", "論壇討論（PTT、Dcard 等）"),
        ("review", "評價平台（Google 地圖、比價站等）"),
        ("social", "社群平台貼文"),
        ("blog", "部落格／個人網站"),
        ("gov", "政府公告／判決書"),
        ("other", "其他"),
    ]),
    ("false_claims", "是否有「可舉證」的不實陳述", [("yes", "有，且有證據"), ("partial", "有爭議，證據不足"), ("no", "沒有，內容屬實或屬意見")]),
    ("personal_info", "是否揭露個人敏感資料（身分證號、電話、住址、帳號、病歷等）", [("yes", "有"), ("no", "沒有")]),
    ("copyright", "是否未經授權轉載客戶擁有版權的內容（文章、圖片、影片）", [("yes", "是"), ("no", "否")]),
    ("platform_violation", "是否違反該平台的規則（人身攻擊、假帳號、利益衝突評論、與本店無關等）", [("yes", "是"), ("no", "否"), ("unsure", "不確定")]),
    ("outdated", "內容是否已過時（事件已解決、判決已改、資訊已更正）", [("yes", "是"), ("no", "否")]),
]

ROUTES: Dict[str, Dict[str, Any]] = {
    "google_outdated": {
        "name": "Google 移除過時內容",
        "eta": "數天至 2 週",
        "odds": "高：原網頁已刪除或負面文字已改掉時",
        "needs": ["確認原網頁已 404／410，或已不包含負面文字", "已被刪掉的關鍵字詞（網頁已修改時填寫）"],
        "link": "https://search.google.com/search-console/remove-outdated-content",
        "note": "這個工具只更新 Google 的快取和摘要，不能刪除仍在線上的內容。",
    },
    "google_personal": {
        "name": "Google 個人資訊移除",
        "eta": "1 至 4 週",
        "odds": "中高：限個人敏感資料，公司資訊不適用",
        "needs": ["當事人本人或其授權代表提出", "標出頁面上的個資位置"],
        "link": "https://support.google.com/websearch/answer/9673730",
        "note": "適用於負責人、員工等個人的資料外洩，不適用於公司本身的評價。",
    },
    "google_legal": {
        "name": "Google 法律移除申請（誹謗）",
        "eta": "2 至 8 週",
        "odds": "中低；附法院判決、調解書或主管機關處分書時明顯提高",
        "needs": ["逐句指出不實的文字", "證明不實的證據", "如有：判決書、調解書、更正聲明", "客戶授權書"],
        "link": "https://support.google.com/legal/answer/3110420",
        "note": "必須如實陳述。屬實的負面報導、合理評論不屬於誹謗，申請會被拒絕。",
    },
    "dmca": {
        "name": "DMCA 侵權移除",
        "eta": "1 至 3 週",
        "odds": "高：能證明客戶擁有版權時",
        "needs": ["客戶原作品的網址或檔案、發佈日期", "侵權頁面與原作的對照", "權利人聲明與簽名"],
        "link": "https://support.google.com/legal/answer/3110420",
        "note": "DMCA 是具法律效力的聲明，虛假申請需負法律責任。只用在真正的侵權轉載。",
    },
    "platform_report": {
        "name": "向來源平台檢舉",
        "eta": "數天至數週",
        "odds": "視平台規則；明確違規（人身攻擊、假帳號、與商家無關）成功率較高",
        "needs": ["對應的平台條款條文", "違規的具體位置（截圖、樓層）"],
        "link": "",
        "note": "依平台的規則檢舉，不要大量灌檢舉或冒用他人帳號。",
    },
    "media_correction": {
        "name": "聯繫媒體更正或補充",
        "eta": "1 至 4 週",
        "odds": "中：有新事實（已和解、已勝訴、已改善）時較高",
        "needs": ["新聞中錯誤或過時的段落", "可公開的佐證資料", "客戶的官方說明稿"],
        "link": "",
        "note": "通常拿到的是「更正」或「加註後續」，媒體很少整篇下架。",
    },
    "author_contact": {
        "name": "聯繫作者或站長",
        "eta": "數天至數週",
        "odds": "中：問題已解決的個人經驗文，作者常願意更新",
        "needs": ["作者的聯絡管道", "客戶已處理此問題的說明"],
        "link": "",
        "note": "語氣以溝通和解決問題為主，不要施壓或提供金錢換刪文。",
    },
    "legal_counsel": {
        "name": "交由律師評估法律途徑",
        "eta": "依案件而定",
        "odds": "取得判決後，可以用來申請 Google 和平台移除",
        "needs": ["完整證據保全（含時間戳的截圖、網頁存檔）", "造成損害的說明"],
        "link": "",
        "note": "存證信函、民刑事訴訟由律師判斷和處理，這裡只整理準備資料。",
    },
    "suppress": {
        "name": "轉入壓制路線",
        "eta": "2 至 8 週以上",
        "odds": "依關鍵字競爭程度而定",
        "needs": ["壓制規劃裡的候選頁面與平台缺口", "可新增的外部平台內容"],
        "link": "",
        "note": "內容屬實、或沒有任何移除依據時，用正面和中性內容把它推出壓制目標範圍（預設第一頁）。",
    },
}


def recommend(t: Dict[str, str]) -> List[Tuple[str, str]]:
    """依分流答案回傳 [(路線, 理由)]，依建議優先順序排列。"""
    out: List[Tuple[str, str]] = []

    def add(route: str, why: str) -> None:
        if route not in [r for r, _ in out]:
            out.append((route, why))

    if not t:
        return out
    state, src = t.get("page_state"), t.get("source_type")
    if state in ("gone", "changed"):
        add("google_outdated", "原網頁已刪除或已修改，Google 的結果還沒更新")
    if t.get("personal_info") == "yes":
        add("google_personal", "頁面含有個人敏感資料")
    if t.get("copyright") == "yes":
        add("dmca", "未經授權轉載客戶的內容")
    if t.get("platform_violation") == "yes" and src in ("forum", "review", "social"):
        add("platform_report", "內容違反來源平台的規則")
    if src == "news" and (t.get("false_claims") in ("yes", "partial") or t.get("outdated") == "yes"):
        add("media_correction", "新聞內容有誤或已過時，可要求更正或加註後續")
    if src in ("blog", "forum", "social") and t.get("outdated") == "yes" and state == "live":
        add("author_contact", "問題已解決，可請作者更新")
    if t.get("false_claims") == "yes":
        add("google_legal", "有可舉證的不實陳述")
        add("legal_counsel", "不實陳述可考慮先取得法律文書，再申請移除")
    if t.get("platform_violation") == "unsure" and src in ("forum", "review", "social"):
        add("platform_report", "可能違反平台規則，先對照條款確認")
    if src == "gov":
        add("suppress", "政府公告、判決書通常無法移除")
    if state == "live" or not out:
        add("suppress", "內容仍在線上：同步進行壓制，避免移除申請期間持續曝光")
    return out
