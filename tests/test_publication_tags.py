"""僅測試單篇作品，不呼叫外部平台。"""
import unittest
from pathlib import Path

from serpwatch.plan import Planner, SCHEMA
from serpwatch.publication_tags import checked_tag, instagram_content, valid_tag
from serpwatch.publishing import publication
from serpwatch.store import Store


class PublicationTagsTests(unittest.TestCase):
    def test_upgrade_keeps_old_keywords_private_and_preserves_draft(self):
        store = Store(Path(":memory:"))
        self.addCleanup(store.conn.close)
        old = SCHEMA.replace(",\n    public_tag TEXT NOT NULL DEFAULT ''", "")
        store.conn.executescript(old)
        with store.conn:
            store.conn.execute("""INSERT INTO plan_tasks(id,client_id,keyword,kind,title,created_at,updated_at)
                VALUES(1,'t','內部監控詞','new','舊標題','a','a')""")
            store.conn.execute("""INSERT INTO task_publications(task_id,version,headline,content,state,updated_at)
                VALUES(1,3,'舊標題','內文','draft','a')""")
        for _ in range(2):
            row = publication(Planner(store, None), 1)
            self.assertEqual((row["version"], row["public_tag"], row["content"]), (3, "", "內文"))
        self.assertFalse(store.conn.execute("pragma foreign_key_check").fetchall())

    def test_no_splitting_normalization_or_external_route(self):
        client = {"keywords": ["圖文_2"]}
        account = {"platform": "vocus", "mode": "browser"}
        task = {"kind": "new"}
        self.assertEqual(checked_tag("圖文_2", account, client, task), "圖文_2")
        for word in ("", "#照片", "圖 文", "🎨", "_", "a,b", "ab\n", "字"*31, None):
            self.assertFalse(valid_tag(word))
        for route in (None, dict(account, mode="webhook"), dict(account, manual=1),
                      dict(account, platform="goodreads"), dict(account, platform="pixnet")):
            with self.assertRaises(ValueError):
                checked_tag("圖文_2", route, client, task)
        with self.assertRaises(ValueError):
            checked_tag("圖文_2", account, client, {"kind":"boost"})

    def test_only_dedupe_whole_tag_in_the_caption(self):
        self.assertEqual(instagram_content("筆記", "#photo", "Photo"), "#photo")
        self.assertEqual(instagram_content("#生活", "筆記", "生活"), "筆記")
        self.assertEqual(instagram_content("筆記", "#生活家", "生活"), "#生活家\n\n#生活")
        self.assertEqual(instagram_content("筆記", "生活", "生活"), "生活\n\n#生活")
