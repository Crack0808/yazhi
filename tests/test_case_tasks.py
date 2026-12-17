"""案件與任務的雙向關聯、工作台設定更新。只使用臨時資料庫。"""
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from html import unescape
from http.server import HTTPServer

from serpwatch.config import Config, ConfigChangedError
from serpwatch.plan import Planner
from serpwatch.web import App
from test_core import Base, signed_in_handler, DAY1, KW, NEG


class CaseTaskTests(Base):
    def setUp(self):
        super().setUp()
        self.save(self.serp({2: NEG, 4: ("https://bad.example/2", "測試品牌 糾紛"),
                             16: ("https://other.example/story", "測試品牌 獲獎")}), DAY1)
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.planner = self.app.planner
        self.cases = self.app.cases
        self.cases.sync(self.store, self.cfg)
        self.first, self.second = [c["id"] for c in self.cases.list()]

    def test_link_existing_task_edit_unlink_and_reopen(self):
        tid = self.planner.add(self.client, "new", "原任務")
        self.app.post(f"/case/{self.first}/status", {"status": "suppress"})
        self.assertEqual(len(self.planner.tasks("t")), 1)
        for case_id in (self.first, self.second, self.first):
            to = self.app.post(f"/plan/task/{tid}", {"client": "t", "case_id": str(case_id),
                                                      "owner": "小明", "action": "link"})
            self.assertIn(f"case_id={case_id}", to)
        planner = Planner(self.store, self.cfg)
        [task] = planner.tasks("t")
        self.assertEqual(task["owner"], "小明")
        self.assertEqual([c["id"] for c in task["cases"]], [self.first, self.second])
        self.assertEqual(len([e for e in self.cases.events(self.first) if e["kind"] == "task"]), 1)
        self.assertIn("解除關聯", self.app.case_page(self.first, {}).decode())
        self.app.post(f"/case/{self.first}/task", {"task_id": str(tid), "action": "unlink"})
        self.assertEqual(planner.tasks_for_case(self.first), [])
        self.assertEqual(planner.tasks_for_case(self.second)[0]["id"], tid)
        self.assertEqual(self.cases.get(self.first)["status"], "suppress")
        with self.store.conn:
            self.store.conn.execute("DELETE FROM cases WHERE id=?", (self.second,))
        self.assertEqual(planner.tasks("t")[0]["cases"], [])
        self.assertEqual(list(self.store.conn.execute("PRAGMA foreign_key_check")), [])

    def test_reject_mismatched_client_or_missing_case_without_writes(self):
        other = dict(self.client, id="other", name="其他客戶")
        self.cfg.clients.append(other)
        tid = self.planner.add(other, "new", "其他客戶任務")
        form = {"client": "other", "case_id": str(self.first), "title": "不應儲存", "action": "link"}
        self.assertIsNone(self.app.post(f"/plan/task/{tid}", form))
        self.assertFalse(self.planner.set_case_link(self.first, tid, True))
        self.assertEqual(self.planner.get(tid)["title"], "其他客戶任務")
        for case in (str(self.first), "99999", "x"):
            self.assertIsNone(self.app.post("/plan/task", dict(form, case_id=case)))
        with self.assertRaises(ValueError):
            self.planner.add(other, "new", "不應儲存", url=NEG[0], case_id=self.first)
        self.assertEqual(len(self.planner.tasks("other")), 1)
        self.assertEqual(other["labels"], {})

    def test_case_planning_forms_and_backlinks_over_http(self):
        server = HTTPServer(("127.0.0.1", 0), signed_in_handler(self.app))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.shutdown)

        def visit(path, data=None):
            body = urllib.parse.urlencode(data).encode() if data is not None else None
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}{path}", body, timeout=5) as resp:
                return resp.read().decode()

        case_path = f"/case/{self.first}"
        case_page = visit(case_path)
        plan_path = unescape(re.search(r'href="([^"]+)">從壓制規劃建立任務', case_page)[1])
        plan = visit(plan_path)
        forms = re.findall(r'<form method="post" action="/plan/task"[^>]*>(.*?)</form>', plan)
        self.assertGreater(len(forms), 2)
        for form in forms:
            self.assertIn(f'name="case_id" value="{self.first}"', form)
        boost = next(form for form in forms if "建立強化任務" in form)
        fields = {key: unescape(value) for key, value in re.findall(r'name="(\w+)" value="([^"]*)"', boost)}
        result = visit("/plan/task", fields)
        self.assertIn(f'案件 #{self.first}</a>', result)
        self.assertNotIn("儲存並關聯此案", result)
        self.assertIn("儲存並關聯此案", visit(f"/plan?client=t&case_id={self.second}"))
        [task] = self.planner.tasks_for_case(self.first)
        self.assertIn(f'#task-{task["id"]}', visit(case_path))
        self.assertNotIn('name="case_id"', visit("/plan?client=t"))
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            visit(f"/plan?client=other&case_id={self.first}")
        self.assertEqual(ctx.exception.code, 404)

    def test_reload_labels_and_monitoring_scope_while_serving(self):
        external = Config(self.cfg_path)
        external.client("t").update(keywords=[], labels={NEG[0]: "negative"})
        external.save()
        self.app.post("/sync", {})
        self.assertIn("已停止監控相關關鍵字", self.app.case_page(self.first, {}).decode())
        self.app.post("/plan/task", {"client": "t", "title": "追蹤", "url": NEG[0]})
        self.app.post("/plan/task", {"client": "t", "title": "新增", "url": "https://other.example/new"})
        saved = Config(self.cfg_path).client("t")
        self.assertEqual(saved["labels"][NEG[0]], "negative")
        self.assertEqual(saved["keywords"], [])
        self.assertEqual(self.planner.analyze(saved)["keywords"], [])

    def test_concurrent_configuration_edit_preserves_manual_changes(self):
        external = Config(self.cfg_path)
        external.client("t")["labels"] = {NEG[0]: "neutral"}
        external.save()
        with self.assertRaises(ConfigChangedError):
            self.planner.add(self.client, "new", "過期資料", keyword=KW, url=NEG[0], case_id=self.first)
        self.assertFalse(self.planner.tasks("t"))
        self.assertEqual(Config(self.cfg_path).client("t")["labels"], {NEG[0]: "neutral"})
