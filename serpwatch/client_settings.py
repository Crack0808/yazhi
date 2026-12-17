"""客戶資料和監控關鍵字的表單操作，僅寫入設定檔。"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from urllib.parse import urlsplit

from .config import Config, ConfigChangedError, active_keywords


def parse_keywords(raw: str) -> list[str]:
    """保留片語內的空格，以及貼上試算表時各欄位的順序。"""
    parts = (s.strip() for s in re.split(r"[\r\n\t,，、]+", raw))
    return list(dict.fromkeys(s for s in parts if s))


def revision(client: dict) -> str:
    data = json.dumps(client, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]


def _new_id(cfg: Config, requested: str) -> str:
    used = {c["id"].casefold() for c in cfg.clients}
    cid = requested.strip()
    if not cid:
        while True:
            cid = "client-" + uuid.uuid4().hex[:10]
            if cid not in used:
                return cid
    # 代號會用作報告檔名，demo 是重建範例的預設對象，index 是報告總覽。
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", cid):
        raise ValueError("客戶代號須以英文字母或數字開頭，限用英數字、連字號和底線，最多 64 字。")
    if cid.casefold() in {"demo", "index"} | used:
        raise ValueError("這個客戶代號已使用或保留，請更換或留空自動產生。")
    return cid


def _domains(raw: str) -> list[str]:
    entries = parse_keywords(raw)
    for entry in entries:
        url = entry if "://" in entry else "https://" + entry
        try:
            p = urlsplit(url)
            if (p.scheme not in {"http", "https"} or not p.hostname or "." not in p.hostname
                    or p.username is not None or re.search(r"[\s\\]", entry)):
                raise ValueError
        except ValueError:
            raise ValueError("自有網域請填寫有效的網域或網址，例如 brand.com.tw 或 facebook.com/brand。") from None
    return entries


def _selection(raw: str, source: list[str]) -> set[str]:
    try:
        items = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        items = None
    if not isinstance(items, list) or not items or not all(isinstance(k, str) for k in items):
        raise ValueError("請先勾選要操作的關鍵字。")
    selected = set(items)
    if not selected.issubset(source):
        raise ValueError("所選關鍵字不在這個客戶的清單內，請重新整理後再試。")
    return selected


def _change_keywords(client: dict, form: dict) -> str:
    action = form["action"]
    active = active_keywords(client)
    active_set = set(active)
    # 若手動編輯設定時同一個詞落在兩份清單，以實際監控的 keywords 為準。
    paused = list(dict.fromkeys(k.strip() for k in client.get("paused_keywords", [])
                                if k.strip() and k.strip() not in active_set))
    if action == "add":
        incoming = parse_keywords(form.get("keywords", ""))
        if not incoming:
            raise ValueError("請輸入至少一個關鍵字。")
        new = [k for k in incoming if k not in active_set]
        if not new:
            return f"清單中的 {len(incoming)} 個關鍵字都已在監控中。"
        resumed = set(new).intersection(paused)
        active.extend(new)
        paused = [k for k in paused if k not in resumed]
        counts = (("新增", len(new) - len(resumed)), ("恢復", len(resumed)),
                  ("略過已監控的", len(incoming) - len(new)))
        msg = "已" + "、".join(f"{label} {n} 個" for label, n in counts if n) + "關鍵字。"
    else:
        source, target = (active, paused) if action == "pause" else (paused, active)
        selected = _selection(form.get("selected", ""), source)
        target.extend(k for k in source if k in selected)
        source[:] = [k for k in source if k not in selected]
        verb = "暫停" if action == "pause" else "恢復"
        msg = f"已{verb}監控 {len(selected)} 個關鍵字。"
    client["keywords"] = active
    if paused:
        client["paused_keywords"] = paused
    else:
        client.pop("paused_keywords", None)
    return msg


def save_client(cfg: Config, form: dict) -> tuple[str, str]:
    """檢查表單版本，套用單一客戶的異動，成功後回傳客戶代號和訊息。"""
    action = form.get("action")
    if action == "create":
        current = None
        cid = _new_id(cfg, form.get("new_id", ""))
        draft = {"id": cid, "name": "", "keywords": parse_keywords(form.get("keywords", "")),
                 "owned_domains": [], "negative_terms": [], "positive_terms": [], "labels": {}}
    else:
        if action not in ("edit", "add", "pause", "resume"):
            raise ValueError("不支援這項客戶操作。")
        current = cfg.find(form.get("client"))
        if current is None:
            raise ValueError("找不到這個客戶，請重新選擇。")
        if form.get("rev") != revision(current):
            raise ConfigChangedError("這個客戶的資料已變更，請重新整理後再試。")
        cid = current["id"]
        draft = current.copy()

    if action in ("create", "edit"):
        name = form.get("name", "").strip()
        if not name:
            raise ValueError("請填寫客戶名稱。")
        if any(c is not current and c["name"].strip().casefold() == name.casefold() for c in cfg.clients):
            raise ValueError("已有同名客戶，請更換名稱或直接編輯現有客戶。")
        draft["name"] = name
        if "owned_domains" in form:
            draft["owned_domains"] = _domains(form["owned_domains"])
        msg = f"已建立客戶，監控清單共 {len(draft['keywords'])} 個關鍵字。" if current is None else "已儲存客戶資料。"
    else:
        msg = _change_keywords(draft, form)

    if current == draft:
        return cid, msg
    # 保留其他元件持有的客戶參照。和任務標記一樣，若存檔失敗就還原記憶體。
    missing_clients = "clients" not in cfg.data
    if current is None:
        cfg.clients.append(draft)
    else:
        before = current.copy()
        current.clear()
        current.update(draft)
    try:
        cfg.save()
    except Exception:
        if current is None:
            cfg.clients.pop()
            if missing_clients:
                cfg.data.pop("clients", None)
        else:
            current.clear()
            current.update(before)
        raise
    return cid, msg
