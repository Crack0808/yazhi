"""把重要提醒推送到 Slack、Google Chat 或 Discord 的 Webhook。

Webhook 網址屬於機密，放在 .env 的 NOTIFY_WEBHOOK，不寫進 clients.json。
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any, Dict, List, Optional

LEVEL_META = {
    "critical": ("▲", "緊急"),
    "serious": ("▲", "注意"),
    "warning": ("●", "留意"),
    "good": ("✓", "好消息"),
}


def build_message(client: Dict[str, Any], analyses: List[Dict[str, Any]], levels: List[str],
                  report_hint: str = "") -> Optional[str]:
    lines = []
    for a in analyses:
        for al in a["alerts"]:
            if al["level"] not in levels:
                continue
            icon, word = LEVEL_META[al["level"]]
            line = f"{icon} {word}｜「{a['keyword']}」{al['text']}（{al['move']}）\n　{al['title']}"
            if al["url"]:
                line += f"\n　{al['url']}"
            lines.append(line)
    if not lines:
        return None
    text = f"【{client['name']}】搜尋結果監控：{len(lines)} 則提醒\n" + "\n".join(lines)
    if report_hint:
        text += f"\n\n報告：{report_hint}"
    return text


def send(webhook: str, fmt: str, text: str, alerts: Optional[List[Dict[str, Any]]] = None) -> None:
    if fmt == "discord":
        payload: Dict[str, Any] = {"content": text if len(text) <= 1900 else text[:1890] + "\n……"}
    elif fmt == "json":
        payload = {"text": text, "alerts": alerts or []}
    else:  # slack、Google Chat 都接受 {"text": ...}
        payload = {"text": text}
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "serpwatch/0.2"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()
