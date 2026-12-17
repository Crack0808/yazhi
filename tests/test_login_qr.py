"""使用虛構帳號與測試字串，驗證離線產生的 Authenticator 圖碼。"""
import hashlib
import re
import unittest
from xml.etree import ElementTree

from serpwatch.login_qr import svg


class LoginQrTests(unittest.TestCase):
    def test_qr_modules_and_quiet_zone(self):
        uri = ("otpauth://totp/SerpWatch:example?secret=TESTDATATESTDATATESTDATATESTDATA"
               "&issuer=SerpWatch&algorithm=SHA1&digits=6&period=30")
        markup = svg(uri)
        self.assertNotIn("TESTDATA", markup)
        image = ElementTree.fromstring(markup)
        self.assertEqual(image.get("viewBox"), "0 0 57 57")
        background, path = image
        self.assertEqual(background.get("fill"), "#fff")
        self.assertEqual(path.get("fill"), "#000")
        pixels = bytearray(57 * 57)
        for x, y in re.findall(r"M(\d+),(\d+)h1v1h-1z", path.get("d")):
            self.assertTrue(4 <= int(x) < 53 and 4 <= int(y) < 53)
            pixels[int(y) * 57 + int(x)] = 1
        # 這組測試圖樣已透過 macOS Core Image 獨立解碼，內容與上面的 URI 完全相同。
        self.assertEqual(hashlib.sha256(pixels).hexdigest(),
                         "e1e23d45c184365094889e67107c918521357ec5efe5879118136f2b09945bd1")

    def test_no_active_markup_or_external_reference(self):
        markup = svg('otpauth://totp/"><script>alert(1)</script>?secret=TESTDATA')
        self.assertTrue(markup.startswith("<svg "))
        self.assertNotIn("<script", markup)
        self.assertNotIn("href=", markup)
        self.assertNotIn("otpauth:", markup)

    def test_manual_fallback(self):
        self.assertEqual(svg(""), "")
        self.assertEqual(svg("otpauth://totp/" + "x" * 3000), "")
