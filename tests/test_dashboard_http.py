"""經由本機連線驗證並行操作、表單轉址和錯誤頁。"""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Event, Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from serpwatch.web import App
from test_core import Base, signed_in_handler, DAY1, KW, NEG


class DashboardHTTPTests(Base):
    def setUp(self):
        super().setUp()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), signed_in_handler(self.app))
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def request(self, path, form=None):
        conn = HTTPConnection(*self.server.server_address, timeout=4)
        try:
            if form is None:
                conn.request("GET", path)
            else:
                conn.request("POST", path, urlencode(form), {"Content-Type": "application/x-www-form-urlencoded"})
            response = conn.getresponse()
            return response.status, response.getheader("Location"), response.read().decode()
        finally:
            conn.close()

    def case_id(self):
        self.save(self.serp({2: NEG}), DAY1)
        self.app.cases.sync(self.store, self.cfg)
        return self.app.cases.list()[0]["id"]

    def test_slow_check_allows_reads_and_notes(self):
        cid = self.case_id()
        path = f"/case/{cid}"
        started, finish = Event(), Event()

        def blocked(url):
            started.set()
            finish.wait(8)
            return "HTTP 200"

        with patch("serpwatch.web.check_url", side_effect=blocked) as check, ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.request, path + "/check", {})
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.request(path)[0], 200)
                self.assertEqual(self.request(path + "/note", {"note": "仍可操作"})[0], 303)
                self.assertFalse(pending.done())
            finally:
                finish.set()
            self.assertEqual(pending.result()[0], 303)
            check.assert_called_once_with(NEG[0])
        events = self.app.cases.events(cid)
        self.assertEqual([e["text"] for e in events if e["kind"] == "check"], ["原網頁檢查：HTTP 200"])
        self.assertIn("仍可操作", [e["text"] for e in events])

    def test_check_result_is_discarded_if_target_changes(self):
        cid = self.case_id()

        def change_target(url):
            with self.app.lock, self.app.store.conn:
                self.app.store.conn.execute("UPDATE cases SET url=? WHERE id=?", ("https://new.example/", cid))
            return "HTTP 404"

        with patch("serpwatch.web.check_url", side_effect=change_target):
            code, _, page = self.request(f"/case/{cid}/check", {})
        self.assertEqual(code, 409)
        self.assertIn("結果未寫入", page)
        self.assertFalse(any(e["kind"] == "check" for e in self.app.cases.events(cid)))

    def test_duplicate_client_redirect_is_private_single_use_and_per_tab(self):
        original = self.cfg_path.read_bytes()
        form = dict(action="create", name=KW)
        with patch.object(self.app, "update_client", wraps=self.app.update_client) as submit:
            urls = []
            for word in ("first-private", "second-private"):
                code, url, _ = self.request("/clients", dict(form, keywords=word))
                self.assertEqual(code, 303)
                self.assertEqual(urlsplit(url).path, "/clients/new")
                self.assertEqual(set(parse_qs(urlsplit(url).query)), {"form_error"})
                self.assertNotIn(word, url)
                urls.append(url)
            self.assertNotEqual(*urls)
            for i, word in ((1, "second-private"), (0, "first-private")):
                code, _, page = self.request(urls[i])
                self.assertEqual(code, 400)
                self.assertIn("已有同名客戶", page)
                self.assertIn(word, page)
                code, _, page = self.request(urls[i])
                self.assertEqual(code, 200)
                self.assertNotIn(word, page)
            self.assertEqual(submit.call_count, 2)
        self.assertEqual(original, self.cfg_path.read_bytes())

    def test_form_errors_return_to_the_right_view_without_credentials(self):
        task = self.app.planner.add(self.client, "new", "草稿")
        form = dict(client="t", csrf=self.app.publisher.csrf, password="private-password",
                    api_key="private-api-key", token="private-token", app_secret="private-secret")
        for path, fields, selected in [
            ("/accounts", dict(action="create", platform="vocus"), dict(new="1", platform="vocus")),
            ("/domains", dict(action="save", tab="articles"), dict(tab="articles", new="1")),
            ("/plan/hosts", dict(action="invalid", tab="directory"), dict(tab="directory")),
            ("/plan/publish", dict(action="draft", task=str(task)), dict(task=str(task))),
            ("/plan/publish/settings", dict(action="save"), {}),
        ]:
            with self.subTest(path=path), patch.object(self.app, "post", side_effect=ValueError("請修正輸入")):
                code, url, _ = self.request(path, dict(form, **fields))
                self.assertEqual(code, 303)
                self.assertEqual(urlsplit(url).path, path)
                params = parse_qs(urlsplit(url).query)
                self.assertTrue(params.pop("form_error"))
                self.assertEqual(params, {k: [v] for k, v in dict(selected, client="t").items()})
                code, _, page = self.request(url)
                self.assertEqual(code, 400)
                self.assertIn("請修正輸入", page)
                for name in ("password", "api_key", "token", "app_secret"):
                    self.assertNotIn(form[name], page)
                self.assertEqual(self.request(url)[0], 200)

    def test_unused_error_page_expires_and_is_bound_to_its_route(self):
        form = dict(action="create", name=KW, keywords="private-draft")
        with patch("serpwatch.web.time") as clock:
            clock.monotonic.return_value = 1
            code, url, _ = self.request("/clients", form)
            self.assertEqual(code, 303)
            self.assertNotIn("private-draft", self.request(url.replace("/clients/new", "/accounts"))[2])
            clock.monotonic.return_value = 125
            code, _, page = self.request(url)
            self.assertEqual(code, 200)
            self.assertNotIn("private-draft", page)

    def test_unknown_page_and_action_have_a_way_back(self):
        for form in (None, {}):
            code, _, page = self.request("/unknown", form)
            self.assertEqual(code, 404)
            self.assertIn("網址可能有誤", page)
            self.assertIn('href="/">', page)
            self.assertIn("返回案件工作台", page)
        self.assertEqual(self.request("/case/99999999999999999999")[0], 404)
        self.assertEqual(self.request("/case/99999999999999999999/check", {})[0], 404)
        self.assertEqual(self.request("/accounts/status?client=missing"), (404, None, "{}"))
