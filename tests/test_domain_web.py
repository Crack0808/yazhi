"""以臨時客戶和本機 HTTP 工作台檢查網域、文章、收錄與排名流程。"""
import threading
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from serpwatch.web import App
from test_core import Base, signed_in_handler, KW
from test_publishing import hidden


class DomainHTTPTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg.clients.append(dict(self.client, id="other", name="其他客戶"))
        self.cfg.save()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        server = ThreadingHTTPServer(("127.0.0.1", 0), signed_in_handler(self.app))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.origin = "http://127.0.0.1:%d" % server.server_port

    def visit(self, path="/domains", form=None, code=200, origin=None):
        req = Request(self.origin+path, urlencode(form).encode() if form else None,
                      headers={"Origin": origin or self.origin})
        try:
            response = urlopen(req, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            text = response.read().decode()
            self.assertEqual(response.status, code, text[-260:])
            return text

    def test_navigation_customer_and_no_queries_on_get(self):
        with patch("serpwatch.domain_feed.discover") as feed, patch("serpwatch.domain_scan.check_domain") as check:
            self.assertIn("網域與收錄", self.visit("/"))
            self.assertIn("連結 WordPress", self.visit("/accounts?client=t"))
            page = self.visit("/domains?client=t")
            self.assertIn("每日自動掃描", page)
            self.assertIn("WordPress 網站", page)
            self.assertIn("長短文與收錄", page)
            self.visit("/domains?client=unknown", code=404)
            self.visit("/domains/results?client=t")
            feed.assert_not_called()
            check.assert_not_called()

    def test_import_csrf_and_scan_scope(self):
        form = dict(hidden(self.visit("/domains?client=t")), action="import", domains="example.tw")
        with patch("serpwatch.domain_watch.Thread") as thread:
            self.visit(form=form, origin="https://other.example", code=403)
            self.visit(form=dict(form, csrf="broken"), code=400)
            self.visit(form=dict(form, domains="https://url.example/"), code=400)
            thread.assert_not_called()
            page = self.visit(form=form)
            self.assertIn("已啟動背景掃描", page)
            thread.assert_called_once()
        with patch("serpwatch.domain_scan.check_domain",
                   return_value=dict(status="redemption", expires_at="", detail="贖回中")):
            thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
        self.assertIn("贖回中", self.visit("/domains/results?client=t"))
        self.assertNotIn("贖回中", self.visit("/domains/results?client=other"))

    def test_wp_and_google_secrets_do_not_render_on_error(self):
        form = hidden(self.visit("/domains?client=t&tab=sites"))
        form.update(site="https://blog.example", username="writer", password="private-test")
        with patch("serpwatch.domain_wp.verify_site", side_effect=ValueError("不允許發文")):
            page = self.visit(form=form, code=400)
            self.assertIn("不允許發文", page)
            self.assertNotIn("private-test", page)
        with patch("serpwatch.domain_wp.verify_site", return_value="作者"):
            page = self.visit(form=form)
        self.assertIn("已驗證發文權限", page)
        self.assertNotIn("private-test", page)
        google = dict(hidden(page), action="link_gsc", grant="private-service-secret")
        page = self.visit(form=google, code=400)
        self.assertNotIn("private-service-secret", page)

    def test_draft_and_ranking_do_not_fake_google_indexing(self):
        new = hidden(self.visit("/domains?client=t&tab=articles&new=1"))
        new.update(action="save", title="短文 <試用>", body="正文</textarea><script>bad()", kind="short", keyword=KW)
        page = self.visit(form=new)
        self.assertNotIn("<script>bad()", page)
        self.assertIn("短文 &lt;試用&gt;", page)
        saved = dict(hidden(page), title="短文", body="正文", kind="short", keyword=KW, action="publish")
        self.visit("/domains?client=other&tab=articles&article="+saved["article"], code=404)
        self.visit(form=saved, code=400)
        site = dict(hidden(self.visit("/domains?client=t&tab=sites")), site="https://blog.example",
                    username="writer", password="private-test")
        with patch("serpwatch.domain_wp.verify_site", return_value="作者"):
            self.visit(form=site)
        url = "https://blog.example/article/"
        saved.update(site_id="1", site_version="1")
        with patch("serpwatch.domain_wp.publish_post", return_value={"post_id":123,"url":url}) as publish:
            published = self.visit(form=saved)
            self.assertIn("WordPress 已確認公開", published)
            self.assertIn("待首次抓取", published)
            self.visit(form=saved, code=400)
            publish.assert_called_once()
        self.save(self.serp({3:(url,"短文")}), "2099-01-01T00:00:00")
        checked = self.visit("/domains?client=t&tab=articles&article="+saved["article"])
        self.assertIn("第 3 名", checked)
        self.assertIn("待檢查", checked)
        self.assertNotIn("Google 已收錄此網址", checked)
