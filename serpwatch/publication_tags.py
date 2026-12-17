"""作者為單篇自有作品選用的公開標籤，與內部監控詞分開儲存。"""
import re
import unicodedata

from .config import active_keywords


def supports_tag(account):
    return bool(account and not account.get("manual") and
                (account["platform"], account["mode"]) in {
                    ("vocus", "browser"), ("instagram", "browser"), ("instagram", "api")})


def valid_tag(word):
    # 使用兩平台通用的單一詞格式。絕不截斷、合併或偷偷改寫追蹤詞。
    return (isinstance(word, str) and 1 <= len(word) <= 30
            and any(c.isalnum() for c in word)
            and all(c == "_" or c.isalnum() for c in word))


def checked_tag(value, account, client, task):
    if value == "":
        return ""
    if task["kind"] != "new" or not supports_tag(account):
        raise ValueError("此帳號或任務不支援公開標籤。請重新確認發布對象。")
    if not valid_tag(value) or value not in active_keywords(client):
        raise ValueError("請重新選擇這位客戶啟用中的單一標籤，或選擇不加標籤。")
    return value


def instagram_content(headline, body, tag):
    """只修改這次送出的說明文字，保留原稿以便重試及換帳號。"""
    def canonical(word):
        return unicodedata.normalize("NFC", word).casefold()

    caption = headline + "\n\n" + body
    existing = re.findall(r"(?<!\w)#(\w+)", caption)
    if not any(canonical(word) == canonical(tag) for word in existing):
        body += "\n\n#" + tag
    if len(headline) + 2 + len(body) > 2200:
        raise ValueError("Instagram 標題、正文、空行與公開標籤合計不可超過 2,200 字。")
    return body
