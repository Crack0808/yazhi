"""只使用記憶體串流與暫存目錄，模擬瀏覽器的 multipart 發布請求。"""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from serpwatch import video_form

TYPE = 'multipart/form-data; boundary="----Upload_37"'
MARK = b"------Upload_37"
ACTION = ("action", b"publish")
CLIP = ("video", b"movie", "video.mp4", "video/mp4")


def multipart(*fields):
    data = bytearray()
    for name, value, *file in fields:
        data.extend(MARK + b'\r\nContent-Disposition: form-data; name="' + name.encode() + b'"')
        if file:
            data.extend(b'; filename="' + file[0].encode() + b'"')
        if len(file) > 1:
            data.extend(b"\r\nContent-Type: " + file[1].encode())
        data.extend(b"\r\n\r\n" + value + b"\r\n")
    return bytes(data + MARK + b"--\r\n")


class Stream(io.BytesIO):
    def __init__(self, data, step):
        super().__init__(data)
        self.step = step

    def read(self, n=-1):
        if not 0 < n <= 65536:
            raise AssertionError("串流讀取超過限制")
        return super().read(min(n, self.step))


class VideoFormTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def parse(self, body, content_type=TYPE, step=65536, length=None):
        return video_form.parse_video(Stream(body, step), content_type, len(body) if length is None else length, self.root)

    def reject(self, body, **kwargs):
        with self.assertRaises(ValueError):
            self.parse(body, **kwargs)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_split_boundaries_binary_content_and_private_generated_path(self):
        clip = b"\xff\x00\r\n" + MARK + b"X\r\n" + MARK + b"--not-a-marker\n\r\n"
        content = "第一行\r\n第二行"
        body = multipart(("content", content.encode()), ("video", clip, "../測試.MOV", "video/quicktime"), ACTION)
        for step in (1, 2, 7, 18, 31, 65536):
            with self.subTest(step=step):
                form = self.parse(body, step=step)
                path = form.pop("_video")
                self.assertEqual(form, {"content":content, "action":"publish"})
                self.assertEqual(path.parent, self.root)
                self.assertEqual(path.suffix, ".mov")
                self.assertNotIn("測試", path.name)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.read_bytes(), clip)
                path.unlink()

    def test_large_binary_without_newlines_is_streamed_and_next_request_is_untouched(self):
        clip = bytes(range(64, 256)) * 20000
        body = multipart(ACTION, ("video", clip, "movie.webm", "video/webm"))[:-2]
        stream = Stream(body + b"NEXT", 65536)
        form = video_form.parse_video(stream, TYPE.replace('"', ''), len(body), self.root)
        self.assertEqual(form["_video"].read_bytes(), clip)
        self.assertEqual(stream.read(4), b"NEXT")

    def test_unsupported_or_duplicate_upload_and_path_injection_leave_no_files(self):
        for fields in ((ACTION,), (CLIP,), (ACTION, CLIP, CLIP), (ACTION, CLIP, ACTION),
                       (ACTION, CLIP, ("_video", b"/tmp/path")), (ACTION, ("video", b"/tmp/path")),
                       (ACTION, CLIP, ("other", b"file", "clip.mp4")), (ACTION, ("video", b"", "empty.mp4")),
                       (ACTION, ("video", b"a", "bad.mkv")), (ACTION, ("video", b"a", "bad.mov", "text/plain")),
                       (CLIP, ("action", b"draft")), (CLIP, ACTION, ("bad", b"\xff"))):
            with self.subTest(fields=fields):
                self.reject(multipart(*fields))

    def test_malformed_headers_truncation_and_length_overrun_are_rejected(self):
        body = multipart(ACTION, CLIP)
        for bad in (body[:-5], body + b"extra", body.replace(b"name=", b"bogus="),
                    body.replace(b"name=", b'name="other"; name='),
                    body.replace(b"Content-Disposition:", b"X: " + b"a" * 9000 + b"\r\nContent-Disposition:"),
                    body.replace(b"------Upload_37", b"other")):
            self.reject(bad)
        for content_type in (None, "text/plain", "multipart/form-data", TYPE + "; boundary=x", TYPE + "\nX: y"):
            self.reject(body, content_type=content_type)
        for length in (0, -1, len(body)-1, len(body)+1, 1026 * 1024 ** 2 + 1):
            self.reject(body, length=length)

    def test_text_budget_and_exact_video_limit_apply_across_chunks(self):
        with patch.object(video_form, "_VIDEO", 5), patch.object(video_form, "_TEXT", 9):
            good = multipart(ACTION, CLIP, ("x", b"12"))
            self.parse(good, step=2)["_video"].unlink()
            self.reject(good.replace(b"movie", b"movies"), step=3)
            self.reject(multipart(ACTION, CLIP, ("x", b"1"), ("y", b"23")), step=1)

    def test_io_failure_after_file_creation_is_sanitized_and_cleaned_up(self):
        data = multipart(ACTION, CLIP)
        stream = io.BytesIO()
        stream.read = unittest.mock.Mock(side_effect=[data[:-25], OSError("local path details")])
        with self.assertRaises(ValueError) as error:
            video_form.parse_video(stream, TYPE, len(data), self.root)
        self.assertNotIn("local path", str(error.exception))
        self.assertEqual(list(self.root.iterdir()), [])
