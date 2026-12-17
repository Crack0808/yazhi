"""各處置路線的草稿。用 【】 標出需要人工補上的地方，送出前一定要逐字確認內容屬實。"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict

from .config import target_label


def _v(value: str, placeholder: str) -> str:
    value = (value or "").strip()
    return value if value else f"【{placeholder}】"


TEMPLATES: Dict[str, str] = {
    "google_outdated": """【Google 移除過時內容：填表參考】

表單網址：https://search.google.com/search-console/remove-outdated-content

1. 網址欄填入：
{url}

2. Google 會自動檢查網頁：
   ・網頁已刪除（404／410）→ 直接送出即可。
   ・網頁仍在、但內容已修改 → 需要填入「已經從網頁上移除的字詞」：
     {removed_words}
     （必須是 Google 搜尋摘要裡有、但現在的網頁上已經找不到的字詞）

3. 送出後記下申請編號，貼到這個案件的紀錄裡。
""",
    "google_personal": """【Google 個人資訊移除：填表參考】

表單入口：https://support.google.com/websearch/answer/9673730

・提出人：{person}（本人或其授權代表）
・結果網址：{url}
・搜尋時使用的關鍵字：{keywords}
・頁面上出現的個人資料：
{details}

注意：只適用於個人敏感資料（身分證號、銀行帳號、私人電話與住址、病歷、私密影像等）。
""",
    "google_legal": """【Google 法律移除申請（誹謗）：陳述內容草稿】

表單入口：https://support.google.com/legal/answer/3110420

申請人：{agency}，受 {client} 委託代為提出（附授權書）
涉及網址：{url}
頁面標題：{title}

一、不實的內容（逐句引用原文）：
{details}

二、為何不實（附證據）：
{evidence}

三、造成的影響：
上述不實陳述出現在以「{keywords}」搜尋 {client} 時的第 {rank} 名，
已對 {client} 的商譽造成具體影響。【補充具體影響，例如客戶詢問、訂單取消】

本人保證以上陳述屬實。

注意：Google 會逐案審查。內容屬實的報導或合理的評論不屬於誹謗，會被拒絕；
若已取得法院判決或調解書，請一併附上，成功率會明顯提高。
""",
    "dmca": """【DMCA 侵權移除通知：草稿】

表單入口：https://support.google.com/legal/answer/3110420
（選「Google 搜尋」→「智慧財產權問題」→「著作權侵權」）

權利人：{client}
代理人：{agency}（附授權書）

一、受侵害的原作品：
{evidence}

二、侵權網址：
{url}

三、侵權說明：
該網頁未經授權，完整（或大量）轉載了上述作品。
{details}

聲明：
本人善意相信上述使用未經著作權人、其代理人或法律授權。
本通知內容正確無誤，本人為著作權人或經授權代表著作權人行事，如有不實願負法律責任。

簽名：【簽名】　日期：{today}
""",
    "platform_report": """【向來源平台檢舉：檢舉內容草稿】

檢舉網址：{url}
標題：{title}

檢舉原因：
該內容違反貴平台的【條款名稱與條號】，具體如下：
{details}

佐證：
{evidence}

懇請依平台規則審查處理，謝謝。
""",
    "media_correction": """【給媒體的更正／補充請求：信件草稿】

收件：{contact}
主旨：關於 貴報導「{title}」的事實補充與更正請求

編輯部您好：

我們是 {client} 的公關代表 {agency}。
關於 貴媒體刊登的報導（{url}），有以下事實需要補充或更正：

{details}

相關佐證資料如下，可提供查證：
{evidence}

懇請 貴編輯部查證後，考慮更正報導內容，或在文末加註後續發展。
若需要 {client} 的正式回應或受訪，我們很樂意配合。

謝謝撥冗。

{agency}
【聯絡人姓名／電話／Email】
""",
    "author_contact": """【給作者或站長：信件草稿】

收件：{contact}

您好：

我們是 {client} 的代表。看到您在「{title}」（{url}）
分享的經驗，非常抱歉當時造成您的不便。

{client} 之後針對這個問題做了以下處理：
{details}

如果您願意，不知道能否在文章中補充後續的處理情況，
讓其他讀者看到更完整的資訊？當然，是否修改完全由您決定。

若您仍有任何問題，也歡迎直接聯繫我們，我們會負責處理。

謝謝您。
【聯絡人姓名／聯絡方式】
""",
    "legal_counsel": """【交給律師前的準備清單】

案件：{title}
網址：{url}
目前排名：第 {rank} 名（關鍵字：{keywords}）

□ 證據保全：完整網頁截圖（含網址與時間）、網頁存檔、留言與分享數
□ 發文者資訊：帳號名稱、可能的身分線索
□ 不實內容逐句整理：
{details}
□ 證明不實的資料：
{evidence}
□ 造成的損害：營收變化、客戶流失、詢問紀錄
□ 過去的溝通紀錄：是否聯繫過作者或平台、對方如何回應

說明：存證信函、訴訟、假處分等由律師判斷與處理。
取得判決或調解書後，可以回到「Google 法律移除申請」和「向來源平台檢舉」提出申請。
""",
    "suppress": """【壓制路線：工作清單】

目標：把「{title}」（目前第 {rank} 名）推出{target_label}
關鍵字：{keywords}

1. 打開壓制規劃，找出排在這條負面結果之後、可以推進{target_label}的可控或正面頁面。
2. 優先強化已有的頁面：更新內容、從客戶的官方管道連過去。
3. 在高權重外部平台新增內容：
   □ YouTube 影片（標題含品牌名）
   □ 新聞稿或業配報導（需標明合作）
   □ 內容平台文章（Medium、方格子等）
   □ 行業媒體專訪、Podcast
4. 每週看監控報告，確認這條負面結果的排名變化。
""",
}


def render(route: str, case: Dict[str, Any], client: Dict[str, Any], settings: Dict[str, Any]) -> str:
    t = case.get("triage") or {}
    values = {
        "url": case["url"],
        "title": case["title"],
        "rank": case["latest_rank"] or case["best_rank"] or "—",
        "keywords": "、".join(case.get("keywords") or []) or "【關鍵字】",
        "client": client.get("legal_name") or client.get("name", "【客戶名稱】"),
        "agency": _v(settings.get("agency_name", ""), "代理公司名稱"),
        "person": _v(t.get("person", ""), "當事人姓名"),
        "details": _v(t.get("details", ""), "具體說明有問題的內容"),
        "evidence": _v(t.get("evidence", ""), "佐證資料"),
        "contact": _v(t.get("contact", ""), "對方聯絡方式"),
        "removed_words": _v(t.get("removed_words", ""), "已從網頁上移除的字詞"),
        "today": date.today().isoformat(),
        "target_label": target_label(int(settings.get("target_rank", 10))),
    }
    return TEMPLATES[route].format(**values)
