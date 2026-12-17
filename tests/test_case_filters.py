"""沿著工作台產生的篩選連結，驗證狀態和客戶可以交叉切換。"""
import re
import threading
import urllib.request
from html import unescape
from http.server import HTTPServer

from serpwatch.web import App
from test_core import Base, signed_in_handler, DAY1, KW, NEG


class CaseFilterTests(Base):
    def test_status_and_client_filters(self):
        self.cfg.clients.append({**self.client, "id": "other", "name": "第二品牌"})
        self.save(self.serp({1: NEG, 2: ("https://bad.example/2", "測試品牌 糾紛")}), DAY1)
        self.store.save_run("other", KW, self.serp({1: NEG}), "test", DAY1)
        app = App(self.cfg)
        self.addCleanup(app.store.conn.close)
        app.cases.sync(self.store, self.cfg)
        opened, closed = [c["id"] for c in app.cases.list("t")]
        removed = app.cases.list("other")[0]["id"]
        app.cases.set_status(closed, "closed")
        app.cases.set_status(removed, "removed")

        with HTTPServer(("127.0.0.1", 0), signed_in_handler(app)) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()

            def visit(path, expected):
                with urllib.request.urlopen(base + path, timeout=5) as response:
                    page = response.read().decode("utf-8")
                ids = [int(i) for i in re.findall(r'href="/case/(\d+)"', page)]
                self.assertCountEqual(ids, expected, path)
                return {label: unescape(url) for url, label in re.findall(r'href="([^"]+)">([^<]+)</a>', page)}

            try:
                links = visit("/", [opened])
                links = visit(links["全部"], [opened, closed, removed])
                links = visit(links[KW], [opened, closed])
                links = visit(links["第二品牌"], [removed])
                links = visit(links["結案"], [])
                links = visit(links["全部客戶"], [closed])
                visit(links["未結案"], [opened])
            finally:
                server.shutdown()
