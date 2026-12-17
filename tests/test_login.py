"""登入狀態、工作階段與驗證碼的邊界條件。"""
import base64
import stat
import time
from unittest.mock import patch

from serpwatch import login
from test_core import Base


class LoginTests(Base):
    def setUp(self):
        super().setUp()
        # HTTP 整合測試使用正式成本。此處只測狀態轉換。
        rounds = patch.object(login, "ITERATIONS", 1000)
        rounds.start()
        self.addCleanup(rounds.stop)
        self.auth = login.WorkbenchAuth(self.cfg)
        self.auth.initialize("admin", "local-test-pw")

    def begin(self):
        token = self.auth.start("ADMIN", "local-test-pw")
        challenge = self.auth.session(token, pending=True)
        secret, _ = self.auth.provisioning(challenge)
        return token, base64.b32decode(secret)

    def test_rfc_and_local_storage(self):
        self.assertEqual(login.totp(b"12345678901234567890", 59 // 30), "287082")
        self.assertEqual(stat.S_IMODE(self.auth.root.stat().st_mode), 0o700)
        for path in (self.auth.db, self.auth.root / "master.key"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with self.assertRaises(ValueError):
            self.auth.initialize("other", "never-accepted")
        token, secret = self.begin()
        self.auth.verify(token, login.totp(secret, int(time.time()) // 30))
        raw = self.auth.db.read_bytes()
        for value in (b"local-test-pw", secret, base64.b32encode(secret)):
            self.assertNotIn(value, raw)
        (self.auth.root / "master.key").unlink()
        with self.assertRaisesRegex(ValueError, "缺少"):
            login.WorkbenchAuth(self.cfg)

    def test_two_pending_setups_cannot_replace_each_other(self):
        first, secret = self.begin()
        other, second_secret = self.begin()
        self.assertNotEqual(secret, second_secret)
        now = int(time.time()) // 30
        cookie, _ = self.auth.verify(first, login.totp(secret, now))
        self.assertIsNone(self.auth.session(other, pending=True))
        with self.assertRaises(ValueError):
            self.auth.verify(other, login.totp(second_secret, now+1))
        # 工作台重啟後綁定與防重播狀態仍有效，舊 Cookie 不再有效。
        another = login.WorkbenchAuth(self.cfg)
        self.assertIsNone(another.session(cookie))
        new = another.start("admin", "local-test-pw")
        self.assertFalse(another.session(new, pending=True)["setup"])
        with self.assertRaises(ValueError):
            another.verify(new, login.totp(secret, now))
        another.verify(new, login.totp(secret, now+1))

    def test_expiration(self):
        with patch.object(login, "time", wraps=time) as clock:
            clock.monotonic.return_value = 100
            token, secret = self.begin()
            self.assertIsNone(self.auth.session(token))
            clock.monotonic.return_value += login.PENDING_SECONDS
            with self.assertRaises(ValueError):
                self.auth.verify(token, login.totp(secret, int(time.time()) // 30))
            token, secret = self.begin()
            cookie, _ = self.auth.verify(token, login.totp(secret, int(time.time()) // 30))
            self.assertIsNotNone(self.auth.session(cookie))
            clock.monotonic.return_value += login.SESSION_SECONDS
            self.assertIsNone(self.auth.session(cookie))

    def test_password_and_otp_limits_cannot_be_reset_by_new_cookie(self):
        with patch.object(login, "time", wraps=time) as clock:
            clock.monotonic.return_value = 100
            for _ in range(5):
                with self.assertRaisesRegex(ValueError, login.INVALID):
                    self.auth.start("Admin", "wrong")
            with self.assertRaisesRegex(ValueError, login.LIMIT):
                self.begin()
            clock.monotonic.return_value += login.ATTEMPT_WINDOW + 1
            token, _ = self.begin()
            for _ in range(5):
                with self.assertRaises(ValueError):
                    self.auth.verify(token, "wrong")
            another, secret = self.begin()
            with self.assertRaisesRegex(ValueError, login.LIMIT):
                self.auth.verify(another, login.totp(secret, int(time.time()) // 30))
