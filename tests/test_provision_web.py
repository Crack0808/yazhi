"""以本機 HTTP 和記憶體中的 VPS 回覆測試實際建站表單及編輯器。"""
import hashlib
import io
import json
import subprocess
from unittest import TestCase
from unittest.mock import patch
from urllib.request import urlopen
from zipfile import ZipFile

from serpwatch import provision_host as host
from test_core import Base, signed_in_handler
import test_domain_web
from test_publishing import hidden


MAIN = "https://main.example"
IP = "8.8.4.4"
NEW = "journal.example"
TOKEN = "only-for-tests"
PW = "mock-password"
KEY = "a"*32
REPLY = dict(ok=True, domain="", network=MAIN, ip=IP, server="nginx")


class TransportTests(TestCase):
    @patch("serpwatch.provision_host.subprocess.run")
    def test_only_static_command_and_stdin(self, run):
        cfg = host.settings("sw-alias",MAIN)
        run.return_value = subprocess.CompletedProcess([],0,json.dumps(REPLY).encode())
        self.assertEqual(host.run(cfg,"check"),dict(server="nginx",ip=IP))
        cmd = run.call_args.args[0]
        self.assertIn("StrictHostKeyChecking=yes",cmd)
        self.assertIn("BatchMode=yes",cmd)
        self.assertEqual(cmd[-1],"/usr/bin/python3 -I /opt/serpwatch-site/host.py")
        title = "文稿測試 $(echo hello)"
        response = dict(REPLY,domain=NEW,username="author",password=PW)
        run.return_value = subprocess.CompletedProcess([],0,json.dumps(response).encode())
        self.assertEqual(host.run(cfg,"create",domain=NEW,key=KEY,title=title)["username"],"author")
        self.assertEqual(run.call_args.args[0],cmd)
        self.assertEqual(json.loads(run.call_args.kwargs["input"])["title"],title)
        for bad in ["-V","abc def","x@y.z","a;echo", "a\nb"]:
            with self.assertRaises(ValueError):
                host.settings(bad,MAIN)
        for bad in [MAIN+"/site","http://main.example","https://localhost"]:
            with self.assertRaises(ValueError):
                host.settings("sw",bad)

    @patch("serpwatch.provision_host.subprocess.run")
    def test_host_identity_error_and_timeout(self, run):
        cfg = dict(host.settings("my-vps",MAIN),ip=IP,server="nginx")
        for wrong in [dict(ip="1.1.1.1"),dict(server="caddy"),dict(network="https://other.example"),
                      dict(domain=NEW),dict(ok=False,error=PW)]:
            run.return_value = subprocess.CompletedProcess([],0,json.dumps(dict(REPLY,**wrong)).encode())
            with self.assertRaises(ValueError) as e:
                host.run(cfg,"check")
            self.assertNotIn(PW,str(e.exception))
        run.side_effect = subprocess.TimeoutExpired("ssh",30,stderr=PW)
        with self.assertRaisesRegex(ValueError,"逾時"):
            host.run(cfg,"check")

    @patch("serpwatch.provision_host.socket.getaddrinfo")
    @patch("serpwatch.provision_host.http.client.HTTPSConnection")
    def test_dns_and_site_proof(self, connection, resolve):
        row = (0,0,0,0,(IP,443))
        resolve.return_value = [row]
        self.assertTrue(host.resolves(NEW,IP))
        resolve.return_value = [row,(0,0,0,0,("127.0.0.1",443))]
        self.assertFalse(host.resolves(NEW,IP))
        response = connection.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = hashlib.sha256(KEY.encode()).hexdigest().encode()
        self.assertTrue(host.proves_route(NEW, IP, KEY))
        self.assertFalse(host.proves_route(NEW, IP, "b"*32))
        response.status = 301
        self.assertFalse(host.proves_route(NEW, IP, KEY))
        connection.assert_called_with(NEW,port=443,timeout=8)


class ProvisionHTTPTests(Base):
    visit = test_domain_web.DomainHTTPTests.visit

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        from serpwatch.web import App
        super().setUp()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        server = ThreadingHTTPServer(("127.0.0.1",0),signed_in_handler(self.app))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever,args=(0.01,),daemon=True).start()
        self.addCleanup(server.shutdown)
        self.origin = "http://127.0.0.1:%d" % server.server_port
        self.path = "/domains?client=t&tab=build"

    def test_download_kit_has_no_actual_secrets(self):
        with urlopen(self.origin+"/domains/serpwatch-site.zip") as page:
            self.assertEqual(page.headers.get_content_type(),"application/zip")
            archive = ZipFile(io.BytesIO(page.read()))
        self.assertIsNone(archive.testzip())
        self.assertEqual(len(archive.namelist()),8)
        self.assertIn("serpwatch-site/host.py",archive.namelist())
        self.assertNotIn("serpwatch-site/config.json",archive.namelist())

    @patch("serpwatch.provision.Thread")
    @patch("serpwatch.provision.dns.verify")
    def test_scan_to_build_and_editor(self, verify, thread):
        self.app.content.watch.change("t","pin",NEW)
        self.assertIn("設定建站",self.visit("/domains?client=t"))
        page = self.visit(self.path+"&domain="+NEW)
        self.assertIn("一鍵建立並綁定",page)
        self.assertIn(NEW,page)
        setup = dict(hidden(page),domain=NEW,action="vps_save",network=MAIN,alias="sw-vps",cf_token=TOKEN)
        self.visit(form=dict(setup,csrf="wrong"),code=400)
        self.visit(form=setup,origin="https://external.example",code=403)
        verify.assert_not_called()
        with patch("serpwatch.provision.host.run",side_effect=ValueError("未啟用多站台")):
            error = self.visit(form=setup,code=400)
            self.assertIn("未啟用多站台",error)
            self.assertNotIn(TOKEN,error)
        with patch("serpwatch.provision.host.run",return_value=dict(ip=IP,server="nginx")):
            page = self.visit(form=setup)
        self.assertNotIn(TOKEN,page)
        self.assertIn(NEW,page)
        self.assertIn("已驗證",page)
        batch = dict(hidden(page),action="vps_start",batch=NEW+" | 測試站",owned="1")
        page = self.visit(form=batch)
        self.assertIn("排隊中",page)
        with patch("serpwatch.provision.host.run",return_value=dict(username="author",password=PW)), \
                patch("serpwatch.provision.dns.ensure",return_value="created"), \
                patch("serpwatch.provision.host.resolves",return_value=True), \
                patch("serpwatch.provision.host.proves_route",return_value=True), \
                patch("serpwatch.domain_wp.verify_site",return_value="編輯"):
            thread.call_args.kwargs["target"]()
        result = self.visit("/domains/builds?client=t")
        self.assertIn("已完成",result)
        self.assertIn("site_id=1",result)
        compose = self.visit("/domains?client=t&tab=articles&new=1&site_id=1")
        self.assertIn('value="1" selected>https://journal.example',compose)
        for value in (TOKEN,PW):
            self.assertNotIn(value,result+compose)

    @patch("serpwatch.provision.Thread")
    @patch("serpwatch.provision_host.run", return_value=dict(ip=IP, server="nginx"))
    @patch("serpwatch.provision_dns.verify")
    @patch("serpwatch.provision_dns.verify_account")
    @patch("serpwatch.provision_godaddy.verify")
    def test_enroll_is_explicit_and_keys_never_echo(self, verify, account, cloudflare, run, thread):
        page = self.visit(self.path)
        self.assertIn("網域託管方式", page)
        self.assertNotIn('name="auto_ns"', page)
        setup = dict(hidden(page), action="vps_save", network=MAIN, alias="sw-vps", cf_token=TOKEN,
                     enroll="godaddy", cf_account=KEY, gd_key="sample-key", gd_secret="sample-secret")
        self.visit(form=setup, origin="https://external.example", code=403)
        self.visit(form=dict(setup, csrf="old"), code=400)
        verify.assert_not_called()
        verify.side_effect = ValueError("無法驗證存取權")
        error = self.visit(form=setup, code=400)
        self.assertIn("無法驗證存取權", error)
        verify.side_effect = None
        page = self.visit(form=setup)
        verify.assert_called_with(setup["gd_key"], setup["gd_secret"])
        self.assertIn('name="auto_ns" value="1">', page)
        self.assertIn("GoDaddy 已連線", page)
        batch = dict(hidden(page), action="vps_start", batch=NEW, owned="1", auto_ns="1")
        self.visit(form=dict(batch, owned=""), code=400)
        self.visit(form=dict(batch, csrf="old"), code=400)
        thread.assert_not_called()
        pending = self.visit(form=batch)
        thread.assert_called_once()
        self.assertIn("GoDaddy 自動託管", pending)
        for key in ("gd_key", "gd_secret", "cf_token"):
            self.assertNotIn(setup[key], page+error+pending+"\n".join(self.app.store.conn.iterdump()))

