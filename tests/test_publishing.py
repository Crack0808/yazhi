"""用本機回音端點和臨時資料測試實際 HTML 表單與發布回執，不會對外發文。"""
import json
import re
import threading
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from serpwatch.config import Config, ConfigChangedError
from serpwatch.publishing import publication
from serpwatch.web import App
from test_core import Base, signed_in_handler, DAY1, KW, NEG

RESULT = "https://blog.example/文章"
SETTINGS = "/plan/publish/settings"
EDIT = "/plan/publish"


def hidden(html):
    return {k: unescape(v) for k, v in re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', html)}


class PublishFlowTests(Base):
    def server(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        return "http://127.0.0.1:%d" % server.server_port

    def setUp(self):
        super().setUp()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.save(self.serp({1: NEG, 6: (RESULT, "文章")}), DAY1)
        self.app.cases.sync(self.store, self.cfg)
        self.case_id = self.app.cases.list("t")[0]["id"]
        self.tid = self.app.planner.add(self.client, "new", "內部代辦", keyword=KW,
                                       platform="vocus", case_id=self.case_id)
        self.url = self.server(signed_in_handler(self.app))
        self.sent = []
        self.response = (200, {"status": "published", "url": RESULT})
        self.fast = False
        test = self

        class Echo(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.sent.append((payload, self.headers))
                if test.fast:
                    test.callback(payload, state=test.fast)
                code, data = test.response
                self.send_response(code)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def log_message(self, *_):
                pass

        self.endpoint = self.server(Echo) + "/private-flow?secret=test-only"
        self.editor = f"{EDIT}?client=t&task={self.tid}&case_id={self.case_id}"

    def visit(self, path, form=None, code=200, headers=None):
        if isinstance(form, dict):
            form = urlencode(form).encode()
        req = Request(self.url + path, form, headers=headers or {})
        try:
            resp = urlopen(req, timeout=4)
        except HTTPError as exc:
            resp = exc
        with resp:
            self.assertEqual(resp.status, code, path)
            return resp.read().decode()

    def connect(self, callback=False):
        page = self.visit(SETTINGS + "?client=t")
        result = self.visit(SETTINGS, dict(hidden(page), endpoint=self.endpoint, token="test-secret",
                                           callback_base=self.url if callback else ""))
        self.assertNotIn("private-flow", result)
        self.assertNotIn("test-secret", result)

    def form(self):
        return dict(hidden(self.visit(self.editor)), action="publish", headline="公開標題", content="第一行\r\n第二行")

    def callback(self, payload, token=None, url=RESULT, code=200, state="published"):
        return self.visit("/publish/callback",
                          json.dumps(dict(request_id=payload["request_id"], status=state, url=url)).encode(),
                          code, {"Content-Type": "application/json",
                                 "Authorization": "Bearer " + (token or payload["callback_token"])})

    def test_disconnected_can_save_draft_then_publish_once(self):
        form = self.form()
        self.visit(EDIT, form, 409)
        page = self.visit(EDIT, dict(form, action="draft", content="</textarea><script>!"))
        self.assertIn("&lt;/textarea&gt;&lt;script&gt;", page)
        self.assertFalse(self.sent)
        self.connect()
        form = self.form()
        page = self.visit(EDIT, form)
        self.assertIn("發布成功", page)
        self.assertIn(RESULT, page)
        self.assertNotIn("test-secret", page)
        self.assertNotIn("private-flow", page)
        self.visit(EDIT, form, 409)
        self.assertNotIn('value="publish"', page)
        self.assertEqual(len(self.sent), 1)
        payload, headers = self.sent[0]
        self.assertEqual(headers["Idempotency-Key"], payload["request_id"])
        self.assertEqual(headers["Authorization"], "Bearer test-secret")
        self.assertNotIn("callback_token", payload)
        self.assertNotIn("內部代辦", str(payload))
        self.assertEqual((payload["operation"], payload["title"], payload["platform"], payload["content"]),
                         ("create", "公開標題", "vocus", "第一行\n第二行"))
        task = self.app.planner.get(self.tid)
        self.assertEqual((task["status"], task["tracking"], task["url"], task["start_rank"]), ("live", 1, RESULT, 6))
        self.assertIn(RESULT, Config(self.cfg.path).client("t")["task_owned_urls"])
        self.assertIn("已發布", self.app.cases.events(self.case_id)[0]["text"])
        self.visit("/plan/task/" + str(self.tid), {"client": "t", "url": "", "status": "todo", "pub_version": "0"})
        self.assertEqual(self.app.planner.get(self.tid)["url"], RESULT)
        self.assertIn("等待發布後首次抓取", self.visit("/plan?client=t"))

    def test_callback_is_bound_to_request_and_idempotent(self):
        self.connect(callback=True)
        self.response = (202, {})
        form = self.form()
        page = self.visit(EDIT, form)
        self.assertIn("等待確認", page)
        payload = self.sent[0][0]
        self.assertEqual(payload["callback_url"], self.url + "/publish/callback")
        self.assertNotIn(payload["callback_token"], page)
        self.callback(payload, token="wrong", code=403)
        self.callback(payload, url="wrong", code=400)
        self.callback(payload, url=payload["callback_url"], code=400)
        self.callback(payload, url=RESULT + "?token=" + payload["callback_token"], code=400)
        self.visit(EDIT, form, 409)
        self.assertEqual(self.app.planner.get(self.tid)["status"], "todo")
        self.callback(payload)
        self.callback(payload)
        self.callback(payload, url="https://blog.example/other", code=409)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.app.planner.get(self.tid)["url"], RESULT)
        self.assertEqual(sum("已發布" in e["text"] for e in self.app.cases.events(self.case_id)), 1)

    def test_callback_can_arrive_before_http_response(self):
        self.connect(callback=True)
        self.fast = "published"
        self.response = (202, {})
        page = self.visit(EDIT, self.form())
        self.assertIn("發布結果", page)
        self.assertEqual(self.app.planner.get(self.tid)["status"], "live")

    def test_inconsistent_early_failure_does_not_unlock_successful_delivery(self):
        self.connect(callback=True)
        self.fast = "failed"
        form = self.form()
        self.assertIn("發布結果", self.visit(EDIT, form))
        self.visit(EDIT, form, 409)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.app.planner.get(self.tid)["url"], RESULT)

    def test_go_to_settings_saves_draft_without_delivery(self):
        form = self.form()
        self.assertIn("發布 Webhook", self.visit(EDIT, dict(form, action="configure")))
        self.assertIn("公開標題", self.visit(self.editor))
        self.assertEqual(publication(self.app.planner, self.tid)["content"], "第一行\n第二行")
        self.assertFalse(self.sent)

    def test_failed_and_pending_require_distinct_retry_paths(self):
        self.connect(callback=True)
        self.response = (400, {})
        page = self.visit(EDIT, self.form())
        self.assertIn("發布失敗", page)
        self.response = (200, {"ok": True})
        page = self.visit(EDIT, self.form())
        self.assertIn("等待確認", page)
        self.assertNotEqual(self.sent[0][0]["request_id"], self.sent[1][0]["request_id"])
        self.callback(self.sent[0][0], code=403)
        self.visit(EDIT, self.form(), 400)
        self.visit(EDIT, dict(hidden(page), action="not_sent"), 400)
        self.visit(EDIT, dict(hidden(page), action="resolve", checked=1, result_url=RESULT))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.planner.get(self.tid)["url"], RESULT)

    def test_local_failure_does_not_require_second_publication(self):
        self.connect()
        with patch.object(self.cfg, "save", side_effect=ConfigChangedError("busy")):
            result = self.visit(EDIT, self.form())
        self.assertIn("更新本機追蹤", result)
        self.assertEqual(publication(self.app.planner, self.tid)["state"], "published")
        self.visit(EDIT, dict(hidden(result), action="sync"))
        self.assertEqual(self.app.planner.get(self.tid)["status"], "live")
        self.assertEqual(len(self.sent), 1)

    def test_reject_unexpected_client_stale_destination_or_invalid_task(self):
        self.connect()
        form = self.form()
        self.visit(EDIT, dict(form, csrf=""), 409)
        self.visit(EDIT, dict(form, channel_rev=""), 409)
        self.visit(EDIT, dict(form, content="  "), 400)
        self.visit(EDIT, dict(form, client="missing"), 404)
        self.visit(EDIT, dict(form, case_id="123456"), 404)
        self.visit(EDIT, form, 403, {"Origin": "https://other.example"})
        self.app.planner.update(self.tid, self.client, {"status": "dropped"}, {})
        self.visit(EDIT, form, 409)
        self.visit(EDIT, self.form(), 400)
        self.assertEqual(self.sent, [])

    def test_update_existing_page_never_marks_it_as_owned(self):
        self.connect()
        tid = self.app.planner.add(self.client, "boost", "更新", url=RESULT)
        self.editor = f"{EDIT}?client=t&task={tid}"
        self.visit(EDIT, self.form())
        payload = self.sent[0][0]
        self.assertEqual((payload["operation"], payload["target_url"]), ("update", RESULT))
        self.assertNotIn(RESULT, self.client["labels"])
