"""在記憶體資料庫中驗證舊版媒體帳號升級失敗時的回滾。"""
import sqlite3
import unittest
from pathlib import Path

from serpwatch.plan import Planner, SCHEMA
from serpwatch.store import Store


class PlanUpgradeTests(unittest.TestCase):
    def test_orphaned_publication_rolls_back_account_upgrade(self):
        store = Store(Path(":memory:"))
        conn = store.conn
        self.addCleanup(conn.close)
        conn.executescript(SCHEMA.replace(",'zernio'", ""))
        conn.executescript("""
            PRAGMA foreign_keys=OFF;
            INSERT INTO media_accounts(id,client_id,platform,alias,mode,profile)
                VALUES(1,'t','vocus','編輯','browser','p1');
            INSERT INTO plan_tasks(id,client_id,kind,title,created_at,updated_at)
                VALUES(1,'t','new','文章','a','a');
            INSERT INTO task_publications(task_id,version,headline,content,state,updated_at,account_id)
                VALUES(1,1,'文章','草稿','draft','a',2);
            PRAGMA foreign_keys=ON;
        """)
        schema = "SELECT sql FROM sqlite_master WHERE name='media_accounts'"
        old = conn.execute(schema).fetchone()[0]
        self.assertNotIn("'zernio'", old)

        with self.assertRaisesRegex(sqlite3.IntegrityError, "媒體帳號外鍵核對失敗"):
            Planner(store, None)

        self.assertFalse(conn.in_transaction)
        self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(conn.execute(schema).fetchone()[0], old)
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='media_accounts_new'").fetchone())
        self.assertEqual(conn.execute("SELECT profile FROM media_accounts WHERE id=1").fetchone()[0], "p1")
        self.assertEqual(conn.execute("SELECT content FROM task_publications WHERE account_id=2").fetchone()[0], "草稿")
