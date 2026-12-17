from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_SETTINGS: Dict[str, Any] = {
    "provider": "serpapi",
    "gl": "tw",
    "hl": "zh-tw",
    "google_domain": "google.com.tw",
    "location": "",
    "device": "desktop",          # desktop 或 mobile
    "depth": 30,                  # 監控範圍：抓前幾名（每 10 名消耗 1 次額度）
    "target_rank": 10,            # 壓制目標：負面結果要推到第幾名之後（10 = 第一頁）
    "autocomplete": True,         # 是否抓 Google 搜尋建議（每個關鍵字多 1 次額度）
    "low_rating": 3.5,            # 地圖評分低於此值視為負面
    "db": "data/serpwatch.db",
    "report_dir": "reports",
    "history_runs": 30,
    "agency_name": "",
    "workbench_port": 8765,
    "notify_format": "slack",     # slack（也適用 Google Chat）、discord、json
    "notify_levels": ["critical", "serious", "warning"],
}

LABELS = ("owned", "positive", "neutral", "negative")


class ConfigChangedError(RuntimeError):
    """避免長時間執行的工作台用過期的設定覆蓋人工修改。"""


def active_keywords(client: Dict[str, Any]) -> List[str]:
    """監控清單以目前的設定為準，保留順序並略過空白和重複項目。"""
    return list(dict.fromkeys(k.strip() for k in client.get("keywords", []) if k.strip()))


def target_label(n: int) -> str:
    """把壓制目標換成好讀的說法：10 → 第一頁、20 → 前 2 頁、15 → 前 15 名。"""
    if n % 10 == 0:
        return "第一頁" if n == 10 else f"前 {n // 10} 頁"
    return f"前 {n} 名"


def load_env(path: Path = ROOT / ".env") -> None:
    """極簡 .env 讀取，不覆蓋已存在的環境變數。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def dump_json(obj: Any, indent: int = 0) -> str:
    """縮排輸出 JSON，但短的字串清單維持在同一行，讓設定檔好讀。"""
    pad = "  " * indent
    if isinstance(obj, dict):
        if not obj:
            return "{}"
        items = [f"{pad}  {json.dumps(k, ensure_ascii=False)}: {dump_json(v, indent + 1)}" for k, v in obj.items()]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(obj, list):
        if not obj:
            return "[]"
        if all(not isinstance(x, (dict, list)) for x in obj):
            parts = [json.dumps(x, ensure_ascii=False) for x in obj]
            flat = "[" + ", ".join(parts) + "]"
            if len(flat) <= 80:
                return flat
            lines: List[str] = []
            cur = ""
            for s in parts:
                if cur and len(cur) + len(s) + 2 > 70:
                    lines.append(cur)
                    cur = s
                else:
                    cur = f"{cur}, {s}" if cur else s
            if cur:
                lines.append(cur)
            return "[\n" + ",\n".join(f"{pad}  {line}" for line in lines) + "\n" + pad + "]"
        items = [f"{pad}  {dump_json(v, indent + 1)}" for v in obj]
        return "[\n" + ",\n".join(items) + "\n" + pad + "]"
    return json.dumps(obj, ensure_ascii=False)


class Config:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.is_absolute():
            self.path = ROOT / self.path
        self._source = self.path.read_text(encoding="utf-8")
        self.data: Dict[str, Any] = json.loads(self._source)
        self.settings: Dict[str, Any] = {**DEFAULT_SETTINGS, **self.data.get("settings", {})}
        self.clients: List[Dict[str, Any]] = self.data.get("clients", [])
        for client in self.clients:
            client.setdefault("keywords", [])
            client.setdefault("owned_domains", [])
            client.setdefault("negative_terms", [])
            client.setdefault("positive_terms", [])
            client.setdefault("labels", {})
        if self.target > self.depth:
            raise SystemExit(f"設定錯誤：target_rank（{self.target}）不能大於 depth（{self.depth}）。")

    @property
    def depth(self) -> int:
        return max(10, int(self.settings["depth"]))

    @property
    def target(self) -> int:
        return max(1, int(self.settings["target_rank"]))

    @property
    def target_label(self) -> str:
        return target_label(self.target)

    @property
    def negative_terms(self) -> List[str]:
        return self.data.get("negative_terms", [])

    @property
    def positive_terms(self) -> List[str]:
        return self.data.get("positive_terms", [])

    def resolve(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else ROOT / p

    def client(self, client_id: str) -> Dict[str, Any]:
        for c in self.clients:
            if c["id"] == client_id:
                return c
        raise SystemExit(f"找不到客戶 id：{client_id}（請檢查 {self.path.name}）")

    def find(self, client_id: Optional[str]) -> Optional[Dict[str, Any]]:
        return next((c for c in self.clients if c["id"] == client_id), None)

    def select(self, client_id: Optional[str]) -> List[Dict[str, Any]]:
        return [self.client(client_id)] if client_id else list(self.clients)

    def changed_on_disk(self) -> bool:
        return self._source != self.path.read_text(encoding="utf-8")

    def save(self) -> None:
        self.data["clients"] = self.clients
        text = dump_json(self.data) + "\n"
        path = self.path.resolve()
        # 在同一目錄寫完再替換，讓同時讀取設定的工作台只看到完整的 JSON。
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            temp = Path(tmp) / path.name
            temp.write_text(text, encoding="utf-8")
            temp.chmod(path.stat().st_mode & 0o777)
            if self.changed_on_disk():
                raise ConfigChangedError("設定檔已被修改，請重新整理後再試。")
            temp.replace(path)
            self._source = text
