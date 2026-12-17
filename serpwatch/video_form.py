"""發布表單的有限長度 multipart 串流。只把素材寫入私有暫存檔。"""
from __future__ import annotations

import os
import re
import tempfile
from email import policy
from email.errors import MessageError
from email.message import Message
from email.parser import HeaderParser
from pathlib import Path

_VIDEO = 1024 ** 3
_IMAGE = 8 * 1024 ** 2
_TEXT = 1024 ** 2
_CHUNK = 64 * 1024
_HEADER = 8192
_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}
_ERROR = "請確認發布表單與附件格式。限一張 8 MiB 以內的 JPEG 或一個 1 GiB 以內的 MP4、MOV 或 WebM。"


def _boundary(content_type):
    if not isinstance(content_type, str) or len(content_type) > 512 or not content_type.isascii():
        raise ValueError
    message = Message(policy=policy.default)
    message["Content-Type"] = content_type
    value = message.get_param("boundary")
    if (message.get_content_type() != "multipart/form-data" or message["Content-Type"].defects
            or not isinstance(value, str) or not re.fullmatch(r"[-0-9a-zA-Z'()+_,./:=? ]{1,70}", value)
            or value.endswith(" ")):
        raise ValueError
    return b"--" + value.encode("ascii")


class _Parts:
    def __init__(self, stream, length, boundary):
        self.stream, self.left = stream, length
        self.buf = bytearray()
        self.marker = re.compile(rb"\r\n" + re.escape(boundary) + rb"(\r\n|--(?=\r\n|\Z))")
        self.keep = len(boundary) + 5
        if self._until(b"\r\n", len(boundary)) != boundary:
            raise ValueError

    def _more(self):
        count = min(_CHUNK, self.left)
        if count <= 0:
            raise ValueError
        chunk = self.stream.read(count)
        if not chunk or len(chunk) > count:
            raise ValueError
        self.left -= len(chunk)
        self.buf.extend(chunk)

    def _until(self, delimiter, limit):
        while True:
            offset = self.buf.find(delimiter)
            if offset > limit or (offset < 0 and len(self.buf) >= limit + len(delimiter)):
                raise ValueError
            if offset >= 0:
                data = bytes(self.buf[:offset])
                del self.buf[:offset + len(delimiter)]
                return data
            self._more()

    def headers(self):
        raw = self._until(b"\r\n\r\n", _HEADER)
        # 瀏覽器直接以 UTF-8 傳送中文檔名，不採用電子郵件的 ASCII 標頭編碼。
        msg = HeaderParser(policy=policy.default).parsestr(raw.decode("utf-8") + "\r\n\r\n")
        if (msg.defects or len(msg.get_all("Content-Disposition", [])) != 1
                or len(msg.get_all("Content-Type", [])) > 1 or msg.get_content_disposition() != "form-data"
                or msg["Content-Disposition"].defects or "Content-Transfer-Encoding" in msg):
            raise ValueError
        name = msg.get_param("name", header="content-disposition")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", name):
            raise ValueError
        return name, msg.get_filename(), msg.get_content_type() if "Content-Type" in msg else ""

    def copy(self, write, limit):
        """只保留可能跨讀取區塊的分隔線尾段，不依賴影片裡的換行。"""
        size = 0
        while True:
            match = self.marker.search(self.buf)
            if match and match.group(1) == b"--" and match.end() == len(self.buf) and self.left:
                self._more()
                continue
            count = match.start() if match else max(0, len(self.buf) - self.keep)
            size += count
            if size > limit:
                raise ValueError
            if count:
                write(self.buf[:count])
            if match:
                final = match.group(1) == b"--"
                del self.buf[:match.end()]
                if final:
                    if len(self.buf) + self.left > 2:
                        raise ValueError
                    while self.left:
                        self._more()
                    if self.buf not in (b"", b"\r\n"):
                        raise ValueError
                return size, final
            del self.buf[:count]
            self._more()


def parse_video(stream, content_type: str, length: int, directory: Path) -> dict:
    """成功後由呼叫端在使用完畢時刪除 _video 或 _image，任何中途失敗在此清理。"""
    path, success = None, False
    try:
        if type(length) is not int or not 0 < length <= _VIDEO + 2 * 1024 ** 2 or directory.is_symlink():
            raise ValueError
        parts = _Parts(stream, length, _boundary(content_type))
        form, remaining = {}, _TEXT
        for _ in range(64):
            name, filename, mime = parts.headers()
            if name in form:
                raise ValueError
            if name in ("video", "image"):
                types = _TYPES if name == "video" else {".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
                field = "_" + name
                suffix = Path(filename or "").suffix.lower()
                if path or suffix not in types or mime not in ("", types[suffix], "application/octet-stream"):
                    raise ValueError
                directory.mkdir(mode=0o700, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=directory, prefix="upload-", suffix=suffix, delete=False) as file:
                    path = Path(file.name)
                    os.fchmod(file.fileno(), 0o600)
                    size, final = parts.copy(file.write, _VIDEO if name == "video" else _IMAGE)
                    if name == "image":
                        file.seek(0)
                        if file.read(3) != b"\xff\xd8\xff" or size < 6:
                            raise ValueError
                        file.seek(-2, os.SEEK_END)
                        if file.read(2) != b"\xff\xd9":
                            raise ValueError
                    if not size:
                        raise ValueError
            else:
                if filename is not None or mime not in ("", "text/plain"):
                    raise ValueError
                value = bytearray()
                size, final = parts.copy(value.extend, remaining)
                remaining -= size
                form[name] = value.decode("utf-8")
            if final:
                if not path or form.get("action") != "publish":
                    raise ValueError
                form[field] = path
                success = True
                return form
        raise ValueError
    except (ValueError, OSError, MessageError, TypeError):
        raise ValueError(_ERROR) from None
    finally:
        if path and not success:
            path.unlink(missing_ok=True)
