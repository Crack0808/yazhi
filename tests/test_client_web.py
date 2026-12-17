"""經由本機表單驗證設定、案件、規劃及報告的連動，全程使用暫存目錄。"""
import json
import re
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from serpwatch.config import Config
from serpwatch.web import App
from test_core import Base, signed_in_handler, DAY1, KW, NEG


class ClientWebTests(Base):
    def setUp(self):
        super().setUp()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        server = ThreadingHTTPServer(("127.0.0.1", 0), signed_in_handler(self.app))
        self.url = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def visit(self, path, form=None, status=200):
        try:
            response = urlopen(self.url + path, None if form is None else urlencode(form).encode(), timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            text = response.read().decode()
            self.assertEqual(response.status, status, text[-250:])
            return text

    def rev(self, page):
        return re.search(r'name="rev" value="([^"]+)"', page).group(1)

    def test_first_customer_and_bulk_paste(self):
        self.cfg.clients.clear()
        self.cfg.save()
        for path in ("/clients", "/", "/plan"):
            self.assertIn('href="/clients/new"', self.visit(path))
        self.assertIn('name="keywords"', self.visit("/clients/new"))
        page = self.visit("/clients", {"action": "create", "name": "品牌＜A＞", "new_id": "brand-A",
                                      "keywords": "官網\n官網 評價，官網"})
        self.assertIn("2 個待首次抓取", page)
        self.assertIn("fetch --client brand-A", page)
        page = self.visit("/clients", {"action": "add", "client": "brand-A", "rev": self.rev(page),
                                      "keywords": "官網 評價\n" + "\n".join(f"門市 {i}" for i in range(120))})
        self.assertIn("122 個待首次抓取", page)
        self.assertEqual(len(Config(self.cfg_path).client("brand-A")["keywords"]), 122)
        self.assertIn('<option value="門市 119">', self.visit("/plan?client=brand-A"))
        self.assertIn("122 個關鍵字", self.visit("/reports/index.html"))
        self.assertEqual(self.store.keywords("brand-A"), [])

    def test_pause_restore_synchronizes_only_the_selected_client(self):
        self.save(self.serp({2: NEG}), DAY1)
        self.app.cases.sync(self.store, self.cfg)
        case_id = self.app.cases.list()[0]["id"]
        self.app.cases.set_status(case_id, "working")
        self.cfg.clients.append({**self.client, "id": "second", "name": "第二個客戶"})
        self.cfg.save()
        self.store.save_run("second", KW, self.serp({3: NEG}), "test", DAY1)
        page = self.visit("/clients?client=t")
        data = {"client": "t", "action": "pause", "selected": json.dumps([KW]), "rev": self.rev(page)}
        paused = self.visit("/clients", data)
        self.assertFalse(self.app.cases.get(case_id)["in_serp"])
        self.assertEqual(self.app.cases.list("second"), [])
        self.assertNotIn(NEG[1], self.visit("/reports/t.html"))
        self.assertIn("已暫停監控", paused)
        self.visit("/clients", {**data, "action": "resume", "rev": self.rev(paused)})
        self.assertEqual(self.app.cases.get(case_id)["latest_rank"], 2)
        self.assertEqual(self.app.cases.get(case_id)["status"], "working")
        self.assertIn(NEG[1], self.visit("/reports/t.html"))
        self.assertEqual(self.app.cases.list("second"), [])

    def test_edit_and_stale_form(self):
        page = self.visit("/clients/edit?client=t")
        form = {"action": "edit", "client": "t", "name": "新客戶 <1>", "rev": self.rev(page)}
        self.assertIn("新客戶 &lt;1&gt;", self.visit("/clients", form))
        self.visit("/clients", {**form, "name": "過期"}, 409)
        self.assertEqual(Config(self.cfg_path).client("t")["name"], "新客戶 <1>")
        self.visit("/clients/edit?client=missing", status=404)

    def test_rejected_id_preserves_input_and_history(self):
        self.store.save_run("archive", KW, self.serp({2: NEG}), "test", DAY1)
        old = self.cfg_path.read_bytes()
        page = self.visit("/clients", {"action": "create", "name": "其他客戶",
                                      "new_id": "ARCHIVE", "keywords": "一\n二 <三>"}, 400)
        self.assertIn("已有歷史資料", page)
        self.assertIn("二 &lt;三&gt;", page)
        self.assertEqual(old, self.cfg_path.read_bytes())
        self.assertEqual(self.store.keywords("archive"), [KW])
