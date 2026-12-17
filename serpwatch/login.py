"""工作台帳號與兩步驟驗證。媒體平台授權由另一套流程管理。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import struct
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from urllib.parse import quote, urlencode

ITERATIONS = 600_000
PENDING_SECONDS = 300
SESSION_SECONDS = 8 * 3600
ATTEMPT_WINDOW = 300
INVALID = "帳號或密碼不正確。"
EXPIRED = "登入已逾時或帳號已變更，請重新登入。"
LIMIT = "嘗試次數過多，請等 5 分鐘再試。"
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin','operator')),
    enabled INTEGER NOT NULL DEFAULT 1,
    factor BLOB,
    last_step INTEGER NOT NULL DEFAULT -1,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS single_admin ON users(role) WHERE role='admin';
CREATE TABLE IF NOT EXISTS key_check (id INTEGER PRIMARY KEY CHECK(id=1), digest BLOB NOT NULL);
"""


def private_root(cfg) -> Path:
    db = cfg.resolve(cfg.settings["db"]).resolve()
    return db.with_name(db.name + ".auth")


def _name(value):
    value = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,39}", value):
        raise ValueError("帳號需以英文字母或數字開頭，限 3–40 個英數字、底線、句點或連字號。")
    return value


def _hash(password, *, minimum=10):
    if len(password.strip()) < minimum or len(password) > 256:
        raise ValueError(f"請使用 {minimum} 到 256 個字元的密碼。")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}"


def _matches(password, encoded):
    algorithm, rounds, salt, expected = encoded.split("$")
    if algorithm != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
    return hmac.compare_digest(digest.hex(), expected)


def totp(key: bytes, step: int) -> str:
    """RFC 6238，Authenticator 預設為 SHA-1，每 30 秒一組六位數。"""
    mac = hmac.digest(key, struct.pack(">Q", step), "sha1")
    off = mac[-1] & 15
    num = int.from_bytes(mac[off:off + 4], "big") & 0x7FFFFFFF
    return f"{num % 1_000_000:06d}"


class WorkbenchAuth:
    def __init__(self, cfg):
        self.root = private_root(cfg)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink():
            raise ValueError("登入資料目錄不可使用符號連結。")
        self.root.chmod(0o700)
        self.db = self.root / "users.sqlite3"
        key = self.root / "master.key"
        if self.db.is_symlink() or key.is_symlink():
            raise ValueError("登入資料檔不可使用符號連結。")
        if not self.db.exists():
            self.db.touch(mode=0o600, exist_ok=True)
        self.db.chmod(0o600)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            check = conn.execute("SELECT digest FROM key_check WHERE id=1").fetchone()
            if not key.exists() and not check and not conn.execute("SELECT 1 FROM users").fetchone():
                with os.fdopen(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                    out.write(secrets.token_bytes(32))
            if not key.is_file():
                raise ValueError("缺少工作台驗證金鑰，請還原原本的登入資料目錄。")
            key.chmod(0o600)
            self._key = key.read_bytes()
            digest = hashlib.sha256(self._key).digest()
            if len(self._key) != 32 or (check and not hmac.compare_digest(check[0], digest)):
                raise ValueError("工作台驗證金鑰不符，請還原原本的登入資料目錄。")
            if not check:
                conn.execute("INSERT INTO key_check VALUES (1,?)", (digest,))
        self._lock = RLock()
        self._sessions = {}
        self._attempts = deque()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(str(self.db))
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialized(self):
        with self._connect() as db:
            return bool(db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone())

    def initialize(self, username, password):
        """只能從本機初始化一次。既有帳號無法透過此處改密碼。"""
        name = _name(username)
        encoded = _hash(password, minimum=8)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users").fetchone():
                raise ValueError("工作台已設定超級管理員。")
            db.execute("INSERT INTO users(username,password_hash,role) VALUES (?,?,'admin')", (name, encoded))

    def _attempt(self, name):
        # 先計入進行中的嘗試，避免同時送出多個請求繞過上限。
        with self._lock:
            now = time.monotonic()
            while self._attempts and self._attempts[0][0] <= now - ATTEMPT_WINDOW:
                self._attempts.popleft()
            if len(self._attempts) >= 60 or sum(k == name for _, k in self._attempts) >= 5:
                raise ValueError(LIMIT)
            entry = (now, name)
            self._attempts.append(entry)
            return entry

    def _success(self, entry):
        with self._lock:
            if entry in self._attempts:
                self._attempts.remove(entry)

    def _new_session(self, fields, lifetime):
        now = time.monotonic()
        with self._lock:
            self._sessions = {k: s for k, s in self._sessions.items() if s["expires"] > now}
            token = secrets.token_urlsafe(32)
            self._sessions[token] = dict(fields, csrf=secrets.token_urlsafe(32), expires=now+lifetime)
            return token

    def logout(self, token):
        with self._lock:
            self._sessions.pop(token, None)

    def session(self, token, *, pending=False):
        with self._lock:
            session = self._sessions.get(token)
            if not session or session["pending"] != pending:
                return None
            if session["expires"] <= time.monotonic():
                self.logout(token)
                return None
            with self._connect() as db:
                row = db.execute("SELECT revision,enabled FROM users WHERE id=?", (session["id"],)).fetchone()
            if not row or not row["enabled"] or session["revision"] != row["revision"]:
                self.logout(token)
                return None
            return session.copy()

    def start(self, username, password, next_url="/"):
        name = username.strip()[:41]
        attempt = self._attempt("password:" + name.lower())
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
        dummy = f"pbkdf2_sha256${ITERATIONS}${'0'*32}${'0'*64}"
        matched = _matches(password[:256], row["password_hash"] if row else dummy)
        if not row or not matched or not row["enabled"] or len(password) > 256:
            raise ValueError(INVALID)
        self._success(attempt)
        fields = {k: row[k] for k in ("id", "username", "role", "revision")}
        fields.update(pending=True, next=next_url, setup=row["factor"] is None,
                      factor=row["factor"] or secrets.token_bytes(32))
        return self._new_session(fields, PENDING_SECONDS)

    def _secret(self, challenge):
        # 每次綁定有獨立隨機值。只憑帳號資料表無法重建驗證器金鑰。
        data = b"SerpWatch TOTP v1" + struct.pack(">Q", challenge["id"]) + challenge["factor"]
        return hmac.digest(self._key, data, "sha256")[:20]

    def provisioning(self, challenge):
        if not challenge["pending"] or not challenge["setup"]:
            raise ValueError("此帳號已綁定。")
        secret = base64.b32encode(self._secret(challenge)).decode("ascii")
        label = "SerpWatch:" + quote(challenge["username"], safe="")
        query = urlencode(dict(secret=secret, issuer="SerpWatch", algorithm="SHA1", digits=6, period=30))
        return secret, f"otpauth://totp/{label}?{query}"

    def verify(self, token, code):
        with self._lock:
            session = self.session(token, pending=True)
            if not session:
                raise ValueError(EXPIRED)
            attempt = self._attempt(f'otp:{session["id"]}')
            secret = self._secret(session)
            now = int(time.time()) // 30
            step = next((s for s in (now, now-1, now+1)
                         if hmac.compare_digest(totp(secret, s).encode(), code.strip().encode())), None)
            if step is None:
                raise ValueError("驗證碼不正確或已過期，請確認手機時間並重新輸入。")
            with self._connect() as db:
                updated = db.execute("""UPDATE users SET last_step=?,factor=?,revision=revision+?
                    WHERE id=? AND enabled=1 AND revision=? AND last_step<?
                    AND (factor IS NULL OR factor=?)""",
                    (step, session["factor"], int(session["setup"]), session["id"],
                     session["revision"], step, session["factor"]))
                if not updated.rowcount:
                    raise ValueError("驗證碼已使用或登入已失效，請等下一組驗證碼或重新登入。")
            self._success(attempt)
            self.logout(token)
            fields = {k: session[k] for k in ("id", "username", "role", "revision")}
            fields["revision"] += int(session["setup"])
            fields["pending"] = False
            return self._new_session(fields, SESSION_SECONDS), session["next"]

    def users(self):
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,username,role,enabled,factor IS NOT NULL AS enrolled FROM users ORDER BY id")]

    def update(self, user, form):
        action = form.get("action")
        if action != "password" and user["role"] != "admin":
            raise PermissionError("只有超級管理員可管理工作台帳號。")
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE id=? AND revision=? AND enabled=1",
                             (user["id"], user["revision"])).fetchone()
            if not row or row["role"] != user["role"] or user["pending"]:
                raise PermissionError(EXPIRED)
            if action == "password":
                attempt = self._attempt(f'change:{user["id"]}')
                if not _matches(form.get("current_password", ""), row["password_hash"]):
                    raise ValueError("目前密碼不正確。")
                self._success(attempt)
                encoded = _hash(form.get("new_password", ""))
                changed = db.execute("UPDATE users SET password_hash=?,revision=revision+1 WHERE id=? AND revision=?",
                                     (encoded, row["id"], row["revision"]))
                if not changed.rowcount:
                    raise PermissionError(EXPIRED)
                return
            if action == "create":
                name = _name(form.get("username", ""))
                encoded = _hash(form.get("password", ""))
                try:
                    db.execute("INSERT INTO users(username,password_hash,role) VALUES (?,?,'operator')", (name, encoded))
                except sqlite3.IntegrityError:
                    raise ValueError("這個帳號已存在，請使用其他名稱。") from None
                return
            operations = {"disable": "enabled=0", "enable": "enabled=1", "reset_mfa": "factor=NULL,last_step=-1"}
            if action not in operations:
                raise ValueError("不支援這項帳號操作。")
            assignment = operations[action]
            if not db.execute(f"UPDATE users SET {assignment},revision=revision+1 WHERE id=? AND role='operator'",
                              (form.get("user_id"),)).rowcount:
                raise ValueError("找不到指定的營運帳號。")
