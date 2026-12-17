"""用記憶體中的清單測試下載與篩選，不連線到外部服務。"""
import io
import socket
import unittest
import zipfile
from unittest.mock import patch

from serpwatch import domain_feed


def inventory(text, filename="expiring_service_no_adult_auctions.csv"):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(filename, text)
    return data.getvalue()


class DomainFeedTests(unittest.TestCase):
    def setUp(self):
        mocked = patch("serpwatch.domain_feed.http.client.HTTPSConnection")
        self.https = mocked.start()
        self.addCleanup(mocked.stop)
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200

    def serve(self, data):
        self.response.read.side_effect = io.BytesIO(data).read

    def test_local_or_filter_skips_invalid_domains_and_duplicates_before_limit(self):
        self.serve(inventory(
            '\ufeffDomain Name, ItemID, Note\r\n'
            'unrelated.com,1,"guide, travel"\r\n'
            'bad_guide.com,2,\r\n'
            'guide.net,3,\r\n'
            'https://guide.com,4,\r\n'
            'TW-GUIDE.COM,5,\r\n'
            'tw-guide.com,6,\r\n'
            'MyTravel.com,7,\r\n'
            'guide.com,8,\r\n'
        ))
        result = domain_feed.discover(["guide", "Travel"], ".COM", 2)
        self.assertEqual(result, ["tw-guide.com", "mytravel.com"])
        self.https.assert_called_once_with("inventory.auctions.godaddy.com", timeout=30)
        self.conn.request.assert_called_once_with(
            "GET", "/expiring_service_no_adult_auctions.csv.zip", headers={"User-Agent": "SerpWatch/1.0"}
        )
        self.conn.close.assert_called_once()

    def test_suffix_matches_only_complete_labels(self):
        data = inventory("id, Domain Name\n1,abc.com.tw\n2,b.com\n3,c.tw\n4,d.net\n5,ecom.tw\n")
        for suffix, expected in [
            ("com.tw", ["abc.com.tw"]),
            ("priority", ["abc.com.tw", "b.com", "c.tw", "ecom.tw"]),
            ("", ["abc.com.tw", "b.com", "c.tw", "d.net", "ecom.tw"]),
            ("org", []),
        ]:
            with self.subTest(suffix=suffix):
                self.serve(data)
                self.assertEqual(domain_feed.discover([], suffix, 10), expected)

    def test_mixed_feed_includes_later_taiwan_listings_when_available(self):
        self.serve(inventory("Domain Name\nfirst.com\nb.com\nc.com\nlocal.tw\nlocal.com.tw"))
        self.assertEqual(domain_feed.discover([], "priority", 3), ["first.com", "local.tw", "local.com.tw"])

    def test_invalid_filters_do_not_start_download(self):
        for args in [(["台北"], "", 5), (["/path"], "", 5), ([], "com?secret", 1), ([], "", 0)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                domain_feed.discover(*args)
        self.https.assert_not_called()

    def test_invalid_archive_filename_encoding_or_csv(self):
        for data in [
            b"not a zip", inventory("Domain Name\nabc.com", "../unsafe.csv"),
            inventory(b"Domain Name\n\xff"), inventory("Domain,Price\na.com,5"),
            inventory("Domain Name,Price\na.com"), inventory('Domain Name\n"abc.com'),
        ]:
            self.serve(data)
            with self.assertRaisesRegex(ValueError, "格式"):
                domain_feed.discover([], "", 2)

    def test_compressed_and_uncompressed_size_caps(self):
        data = inventory("Domain Name\nabc.com\n")
        for cap in ("_MAX_DOWNLOAD", "_MAX_CSV"):
            self.serve(data)
            with patch.object(domain_feed, cap, 15), self.assertRaisesRegex(ValueError, "大小限制"):
                domain_feed.discover([], "", 1)

    def test_network_errors_are_localized_and_redirects_are_not_followed(self):
        self.response.status = 302
        with self.assertRaisesRegex(ValueError, "下載失敗"):
            domain_feed.discover([], "", 1)
        self.conn.request.assert_called_once()
        self.response.status = 200
        for error, message in [(TimeoutError(), "逾時"), (socket.timeout(), "逾時"), (OSError("private"), "無法下載")]:
            self.response.read.side_effect = error
            with self.assertRaisesRegex(ValueError, message) as exc:
                domain_feed.discover([], "", 1)
            self.assertNotIn("private", str(exc.exception))
        self.assertEqual(self.conn.close.call_count, self.https.call_count)
