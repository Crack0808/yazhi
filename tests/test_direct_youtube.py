"""YouTube 本機封閉測試，HTTP、OAuth 和影片內容均模擬。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from serpwatch import direct_youtube as youtube

CHANNEL = "UC" + "a" * 22
OTHER = "UC" + "b" * 22
VIDEO = "AaBbCcDdEe0"
TOKEN = "fake-access-token"
SESSION = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id=opaque_ID"
GRANT = dict(token=TOKEN, subject=CHANNEL, target=CHANNEL, identity="測試頻道")
MINE = dict(id=CHANNEL, snippet={"title": "測試頻道"})
PUBLIC = dict(id=VIDEO, snippet={"channelId": CHANNEL},
              status={"uploadStatus": "processed", "privacyStatus": "public"},
              processingDetails={"processingStatus": "succeeded"})


class YouTubeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name).resolve() / "test.mp4"
        self.file.write_bytes(b"mock video")
        self.payload = dict(title="標題", content="說明", operation="create", video_path=str(self.file))
        for key, path in (("api", "request"), ("https", "http.client.HTTPSConnection"), ("sleep", "time.sleep")):
            mocked = patch("serpwatch.direct_youtube." + path)
            setattr(self, key, mocked.start())
            self.addCleanup(mocked.stop)
        self.api.side_effect = self.request
        self.location = SESSION
        self.mine = {"items": [MINE]}
        self.video = {"items": [PUBLIC]}
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value
        self.response.status = 201
        self.response.read.return_value = json.dumps({"id": VIDEO}).encode()

    def request(self, method, url, *, token, params, **kwargs):
        self.assertEqual(token, TOKEN)
        if method == "GET" and url.endswith("/channels"):
            self.assertEqual(params["mine"], "true")
            return self.mine, {}
        if method == "POST":
            self.assertEqual(url, "https://www.googleapis.com/upload/youtube/v3/videos")
            self.assertEqual(params, dict(part="snippet,status", uploadType="resumable"))
            return {}, {"location": self.location}
        self.assertEqual((method, url), ("GET", "https://youtube.googleapis.com/youtube/v3/videos"))
        self.assertEqual(params["id"], VIDEO)
        return self.video, {}

    def publish(self, **fields):
        result = youtube.publish("youtube", GRANT, {**self.payload, **fields})
        for private in (TOKEN, str(self.file), "opaque_ID"):
            self.assertNotIn(private, str(result))
        return result

    def test_identity_requires_one_owned_channel(self):
        self.assertEqual(youtube.identify("youtube", TOKEN), dict(subject=CHANNEL, target=CHANNEL, identity="測試頻道"))
        for mine in ({}, {"items": [MINE, MINE]}, {"items": [MINE], "nextPageToken": "next"},
                     {"items": [MINE], "pageInfo": {"totalResults": 2}},
                     {"items": [dict(MINE, id="other")]}, {"items": [dict(MINE, snippet={"title": TOKEN})]}):
            with self.subTest(mine=mine), self.assertRaises(ValueError):
                self.mine = mine
                youtube.identify("youtube", TOKEN, CHANNEL)

    def test_wrong_or_changed_channel_stops_before_upload(self):
        self.mine = {"items": [dict(MINE, id=OTHER)]}
        self.assertEqual(self.publish()[0], "failed")
        self.assertEqual(youtube.publish("youtube", dict(GRANT, target=OTHER), self.payload)[0], "failed")
        self.assertEqual(self.api.call_count, 1)
        self.https.assert_not_called()

    def test_auth_error_does_not_echo_credentials(self):
        self.api.side_effect = youtube.APIError(403, {"message": TOKEN})
        with self.assertRaises(ValueError) as error:
            youtube.identify("youtube", TOKEN)
        self.assertNotIn(TOKEN, str(error.exception))
        self.assertEqual(self.publish()[0], "failed")
        self.https.assert_not_called()

    def test_public_upload_streams_once_and_verifies_video_and_channel(self):
        def upload(method, path, body, headers):
            self.assertEqual(method, "PUT")
            self.assertEqual(path, SESSION.split("googleapis.com")[1])
            self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
            self.assertEqual((headers["Content-Length"], headers["Content-Type"]), ("10", "video/mp4"))
            self.assertEqual(body.read(), b"mock video")
        self.conn.request.side_effect = upload
        result = self.publish(made_for_kids=False, contains_synthetic_media=True)
        self.assertEqual(result[:2], ("published", "https://www.youtube.com/watch?v=" + VIDEO))
        self.assertEqual([c.args[0] for c in self.api.call_args_list], ["GET", "POST", "GET"])
        setup = self.api.call_args_list[1].kwargs
        self.assertEqual(setup["headers"], {"X-Upload-Content-Length": "10", "X-Upload-Content-Type": "video/mp4"})
        self.assertEqual(setup["json_body"], {
            "snippet": {"title": "標題", "description": "說明"},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True},
        })
        self.conn.request.assert_called_once()
        self.conn.close.assert_called_once()
        self.assertTrue(self.file.exists())

    def test_private_or_unlisted_is_uploaded_only_after_readback(self):
        for privacy in ("private", "unlisted"):
            with self.subTest(privacy=privacy):
                self.video = {"items": [dict(PUBLIC, status={"privacyStatus": privacy, "uploadStatus": "processed"})]}
                result = self.publish(video_privacy=privacy)
                self.assertEqual(result[:2], ("uploaded", "https://www.youtube.com/watch?v=" + VIDEO))
                self.assertIn("不追蹤", result[2])
                self.assertEqual(self.api.call_args_list[-2].kwargs["json_body"]["status"]["privacyStatus"], privacy)
                self.assertEqual(self.api.call_args.args[0], "GET")

    def test_private_upload_requires_expected_visibility_channel_and_video(self):
        private = dict(PUBLIC, status={"privacyStatus": "private", "uploadStatus": "processed"})
        for actual in (PUBLIC, dict(private, id="AaBbCcDdEe1"), dict(private, snippet={"channelId": OTHER}),
                       dict(private, status={"privacyStatus": "private", "uploadStatus": "rejected"}),
                       dict(private, processingDetails={"processingStatus": "failed"})):
            with self.subTest(video=actual):
                self.video = {"items": [actual]}
                self.assertEqual(self.publish(video_privacy="private")[:2], ("pending", ""))
        self.video = {"items": [private]}
        self.assertEqual(self.publish(video_privacy="unlisted")[:2], ("pending", ""))
        self.sleep.assert_not_called()

    def test_requested_public_but_private_is_not_retried(self):
        self.video = {"items": [dict(PUBLIC, status={"privacyStatus": "private", "uploadStatus": "uploaded"})]}
        state, url, message = self.publish()
        self.assertEqual((state, url), ("pending", ""))
        self.assertIn("私人", message)
        self.sleep.assert_not_called()
        self.conn.request.assert_called_once()

    def test_unfinished_processing_uses_bounded_read_only_polling(self):
        processing = dict(PUBLIC, status={"privacyStatus": "public", "uploadStatus": "uploaded"},
                          processingDetails={"processingStatus": "processing"})
        self.video = {"items": [processing]}
        self.assertEqual(self.publish()[:2], ("pending", ""))
        waits = [call.args[0] for call in self.sleep.call_args_list]
        self.assertEqual(sum(waits), 900)
        self.assertLess(waits[0], 10)
        self.assertTrue(all(30 <= delay <= 60 for delay in waits[3:]))
        self.assertTrue(all(call.args[0] == "GET" for call in self.api.call_args_list[2:]))
        self.conn.request.assert_called_once()

    def test_delayed_visibility_then_conversion_after_several_minutes(self):
        processing = dict(PUBLIC, status={"privacyStatus": "public", "uploadStatus": "uploaded"},
                          processingDetails={"processingStatus": "processing"})
        self.api.side_effect = ([(self.mine, {}), ({}, {"location": SESSION}), ({"items": []}, {})]
                                + [({"items": [processing]}, {})] * 9 + [(self.video, {})])
        self.assertEqual(self.publish()[0], "published")
        self.assertGreater(sum(call.args[0] for call in self.sleep.call_args_list), 180)
        self.conn.request.assert_called_once()

    def test_media_type_is_identical_for_session_and_video(self):
        self.location = SESSION.replace("www.", "youtube.")
        for suffix, mime in ((".mov", "video/quicktime"), (".WEBM", "video/webm")):
            with self.subTest(suffix=suffix):
                path = self.file.with_suffix(suffix)
                path.write_bytes(b"mock")
                self.assertEqual(self.publish(video_path=path)[0], "published")
                self.assertEqual(self.api.call_args_list[-2].kwargs["headers"]["X-Upload-Content-Type"], mime)
                self.assertEqual(self.https.call_args.args[0], "youtube.googleapis.com")
                self.assertEqual(self.conn.request.call_args.kwargs["headers"]["Content-Type"], mime)

    def test_network_error_before_or_after_transfer(self):
        error = youtube.APIError(0)
        self.api.side_effect = [(self.mine, {}), error]
        self.assertEqual(self.publish()[0], "failed")
        self.https.assert_not_called()
        self.api.side_effect = [(self.mine, {}), ({}, {"location": SESSION}), error]
        self.assertEqual(self.publish()[:2], ("pending", ""))
        self.conn.request.assert_called_once()

    def test_bad_task_or_media_never_contacts_the_api(self):
        self.file.with_suffix(".mov").touch()
        linked = self.file.with_suffix(".webm")
        linked.symlink_to(self.file)
        for fields in (dict(operation="update"), dict(platform="x"), dict(target_url="https://example.org/"),
                       dict(video_path="name.mp4"), dict(video_path=linked), dict(video_path=self.file.with_suffix(".mov")),
                       dict(video_path=""), dict(video_privacy="unknown"), dict(made_for_kids="no"),
                       dict(title="x" * 101), dict(content="說" * 1667), dict(title="<b>"), dict(content=">")):
            with self.subTest(fields=list(fields)):
                self.assertEqual(self.publish(**fields)[0], "failed")
        self.api.assert_not_called()
        self.https.assert_not_called()

    def test_bad_session_is_not_followed(self):
        for location in ("", None, SESSION.replace("https:", "http:"), SESSION.replace("www.", "untrusted."),
                         SESSION.replace(".com/", ".com.example/"), SESSION.replace(".com/", ".com:444/"),
                         SESSION.replace("www.", "user@www."), SESSION.replace("/upload/", "/other/"),
                         SESSION + "#x", SESSION + "&upload_id=two", SESSION + "\r\nX: y", SESSION.split("?")[0]):
            with self.subTest(location=location):
                self.location = location
                self.assertEqual(self.publish()[0], "failed")
        self.https.assert_not_called()

    def test_transfer_errors_do_not_retry(self):
        for status, raw in ((308, b""), (301, b""), (500, b""), (201, b"invalid"), (201, b"{}"),
                            (201, b'{"id":"invalid"}'), (201, b"x" * 140000)):
            with self.subTest(code=status, length=len(raw)):
                self.response.status, self.response.read.return_value = status, raw
                self.assertEqual(self.publish()[:2], ("pending", ""))
                self.conn.request.assert_called_once()
                self.conn.request.reset_mock()
        self.conn.request.side_effect = ConnectionResetError(TOKEN)
        self.assertEqual(self.publish()[:2], ("pending", ""))
        self.conn.request.assert_called_once()

    def test_pending_on_mismatch_failed_review_or_unknown_visibility(self):
        for video in ({}, dict(PUBLIC, id="AaBbCcDdEe1"), dict(PUBLIC, snippet={"channelId": OTHER}),
                      dict(PUBLIC, status={"privacyStatus": "private", "uploadStatus": "processed"}),
                      dict(PUBLIC, status={"privacyStatus": "public", "uploadStatus": "rejected"}),
                      dict(PUBLIC, status={"privacyStatus": "public", "uploadStatus": "uploaded"}),
                      dict(PUBLIC, processingDetails={"processingStatus": "processing"})):
            with self.subTest(video=video):
                self.video = {"items": [video]}
                self.assertEqual(self.publish()[:2], ("pending", ""))
                self.conn.request.assert_called_once()
                self.conn.request.reset_mock()

    def test_processing_rechecks_read_only_and_does_not_reupload(self):
        first = dict(PUBLIC, status={"uploadStatus": "uploaded", "privacyStatus": "public"},
                     processingDetails={"processingStatus": "processing"})
        self.api.side_effect = [(self.mine, {}), ({}, {"location": SESSION}), ({"items": [first]}, {}), (self.video, {})]
        self.assertEqual(self.publish()[0], "published")
        self.assertEqual([c.args[0] for c in self.api.call_args_list], ["GET", "POST", "GET", "GET"])
        self.conn.request.assert_called_once()
