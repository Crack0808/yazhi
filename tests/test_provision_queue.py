"""離線測試建站工作佇列與中斷恢復。Cloudflare、SSH、DNS、TLS 及 WP 皆為模擬。"""
import json
from unittest.mock import call, patch

from serpwatch.provision import LIMIT, parse_batch
from serpwatch.web import App
from test_core import Base


NETWORK = "https://main.example"
DOMAIN = "journal.example"
ALIAS = "my-vps"
IP = "1.1.1.1"
TOKEN = "mock-cloudflare-token"
PASSWORD = "mock-author-password"
HOST = dict(server="caddy", ip=IP)


class ProvisionCase(Base):
    def setUp(self):
        super().setUp()
        self.cfg.clients.append(dict(self.client, id="second", name="第二位客戶"))
        self.cfg.save()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.queue = self.app.provision
        self.thread = self.stub("provision.Thread")
        self.time = self.stub("provision.time")
        self.time.time.return_value = 1800000000
        self.verify = self.stub("provision.dns.verify")
        self.ensure = self.stub("provision.dns.ensure", return_value="exists")
        self.ssh = self.stub("provision.host.run", side_effect=self.host_result)
        self.resolves = self.stub("provision.host.resolves", return_value=True)
        self.proves = self.stub("provision.host.proves_route", return_value=True)
        self.wp = self.stub("domain_wp.verify_site", return_value="網站編輯")

    def stub(self, name, **options):
        mock = patch("serpwatch." + name, **options)
        self.addCleanup(mock.stop)
        return mock.start()

    @staticmethod
    def host_result(config, action, **fields):
        if action == "create":
            return dict(HOST, username="site-author", password=PASSWORD)
        return HOST.copy()

    def post(self, action, client="t", **fields):
        form = dict(client=client, action=action, csrf=self.app.publisher.csrf,
                    revision=self.queue.config(client).get("profile", ""))
        result = self.queue.post({**form, **fields})
        self.assertNotIn(TOKEN, result)
        self.assertNotIn(PASSWORD, result)
        return result

    def configure(self, client="t", **changes):
        self.post("vps_save", client, **{**dict(alias=ALIAS, network=NETWORK, cf_token=TOKEN), **changes})
        cfg = self.queue.config(client)
        self.ssh.reset_mock()
        return cfg

    def start(self, batch=DOMAIN, client="t"):
        self.post("vps_start", client, batch=batch, owned="1")

    def drain(self):
        self.assertTrue(self.queue.worker)
        self.thread.return_value.start.assert_called_once()
        self.thread.call_args.kwargs["target"]()
        self.assertFalse(self.queue.worker)
        self.thread.reset_mock()

    def advance(self, seconds):
        self.time.time.return_value += seconds
        self.queue.tick()

    def job(self, client="t"):
        jobs = self.queue.jobs(client)
        self.assertEqual(len(jobs), 1)
        return jobs[0]

    def actions(self):
        return [c.args[1] for c in self.ssh.call_args_list]


class ProvisionQueueTests(ProvisionCase):
    def test_configuration_verifies_before_commit_and_removal_forgets_only_local_grant(self):
        args = dict(alias=ALIAS, network=NETWORK, cf_token=TOKEN)
        for change in (dict(alias="-option"), dict(network=NETWORK + "/directory"), dict(cf_token=""),
                       dict(csrf="old"), dict(revision="old")):
            with self.assertRaises(ValueError):
                self.post("vps_save", **{**args, **change})
        self.verify.assert_not_called()
        self.ssh.assert_not_called()
        self.post("vps_save", **args)
        self.verify.assert_called_once_with(TOKEN)
        self.assertEqual(self.actions(), ["check"])
        self.assertNotIn(TOKEN, str(self.ssh.call_args))
        cfg = self.queue.config("t")
        self.assertEqual((cfg["network"], cfg["alias"], cfg["ip"], cfg["server"]), (NETWORK, ALIAS, IP, "caddy"))
        private = self.app.direct.root / ("deployment-" + cfg["profile"] + ".json")
        self.assertEqual(private.stat().st_mode & 0o077, 0)
        self.assertEqual(json.loads(private.read_text())["token"], TOKEN)
        self.assertNotIn(TOKEN, "\n".join(self.app.store.conn.iterdump()))
        self.ssh.side_effect = ValueError("無法確認主機")
        with self.assertRaises(ValueError):
            self.post("vps_save", **dict(args, cf_token="replacement"))
        self.assertEqual(self.queue.config("t"), cfg)
        self.assertEqual(json.loads(private.read_text())["token"], TOKEN)
        self.post("vps_remove")
        self.assertFalse(private.exists())
        self.assertEqual(self.queue.config("t"), {})
        self.ensure.assert_not_called()

    def test_batch_requires_authorization_and_rejects_invalid_or_conflicting_input(self):
        with self.assertRaises(ValueError):
            self.start()
        self.configure()
        with self.assertRaises(ValueError):
            self.post("vps_start", batch=DOMAIN)
        for text in ("", "main.example", "www.main.example", "www." + DOMAIN, "https://wrong.example", DOMAIN + "|<tag>",
                     DOMAIN + "|a\n" + DOMAIN + "|b", "\n".join(f"blog{i}.example" for i in range(LIMIT + 1))):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.start(text)
        self.assertEqual(parse_batch(" Journal.Example. | 讀書會\njournal.example|讀書會\nnext.example", NETWORK),
                         {DOMAIN: "讀書會", "next.example": "next.example"})
        self.assertFalse(self.queue.jobs("t"))
        self.thread.assert_not_called()
        self.ssh.assert_not_called()

    def test_serial_batch_binds_each_site_only_after_two_route_proofs(self):
        self.configure()
        self.start(DOMAIN + "|生活\nJOURNAL.EXAMPLE|生活\nsecond.example")
        self.queue.tick()
        self.thread.assert_called_once()
        self.drain()
        self.assertEqual(self.actions(), ["check", "route", "create"] * 2)
        self.assertEqual(self.ensure.call_args_list, [call(DOMAIN, IP, TOKEN), call("second.example", IP, TOKEN)])
        keys = []
        for i, domain in enumerate((DOMAIN, "second.example")):
            commands = self.ssh.call_args_list[i * 3:i * 3 + 3]
            key = commands[0].kwargs["key"]
            keys.append(key)
            self.assertRegex(key, "^[a-f0-9]{32}$")
            for command in commands:
                self.assertEqual(command.kwargs, dict(domain=domain, title="生活" if not i else domain, key=key))
                self.assertNotIn(TOKEN, str(command))
        self.assertNotEqual(*keys)
        self.assertEqual(self.proves.call_args_list, [call(DOMAIN, IP, keys[0])] * 2 +
                         [call("second.example", IP, keys[1])] * 2)
        self.assertEqual(self.wp.call_count, 2)
        for job in self.queue.jobs("t"):
            self.assertEqual((job["state"], job["step"], job["connected"]), ("done", "done", 1))
            self.assertNotIn("task_key", job)
            site = self.app.content.site("t", job["site_id"])
            self.assertEqual(site["site"], "https://" + job["domain"])
        self.assertFalse(self.app.content.articles("t"))
        self.assertFalse(self.app.content.sites("second"))
        self.assertNotIn(PASSWORD, "\n".join(self.app.store.conn.iterdump()))

    def test_foreign_customer_and_overlap_rejections_roll_back_whole_batch(self):
        self.configure()
        self.configure("second")
        self.start()
        job = self.job()
        with self.assertRaises(ValueError):
            self.start("other.example\n" + DOMAIN, "second")
        self.assertFalse(self.queue.jobs("second"))
        with self.assertRaises(ValueError):
            self.post("vps_stop", "second", job=job["id"])
        with self.assertRaises(ValueError):
            self.post("vps_remove")
        self.drain()
        with self.assertRaises(ValueError):
            self.start(DOMAIN, "second")
        with self.assertRaises(ValueError):
            self.post("vps_retry", job=job["id"])
        self.assertEqual(self.actions().count("create"), 1)

    def test_dns_and_https_resume_rechecks_cloudflare_without_duplicate_writes(self):
        self.configure()
        self.resolves.side_effect = [False, True, True, True]
        self.proves.side_effect = [False, True, True]
        self.start()
        self.drain()
        self.assertEqual((self.job()["state"], self.job()["step"]), ("waiting", "resolve"))
        self.assertEqual(self.actions(), ["check"])
        self.advance(59)
        self.thread.assert_not_called()
        self.advance(1)
        self.drain()
        self.assertEqual((self.job()["state"], self.job()["step"]), ("waiting", "tls"))
        self.assertEqual(self.actions(), ["check", "route"])
        self.wp.assert_not_called()
        self.advance(60)
        self.drain()
        self.assertEqual(self.actions(), ["check", "route", "create"])
        self.assertEqual(self.ensure.call_args_list, [call(DOMAIN, IP, TOKEN)] +
                         [call(DOMAIN, IP, TOKEN, dry_run=True)] * 2)
        self.assertEqual(self.job()["state"], "done")
        self.wp.assert_called_once_with("https://" + DOMAIN, "site-author", PASSWORD)

    def test_dns_change_while_waiting_stops_before_another_change(self):
        self.configure()
        self.ensure.side_effect = ["created", "missing"]
        self.resolves.return_value = False
        self.start()
        self.drain()
        self.advance(60)
        self.drain()
        self.assertEqual(self.job()["state"], "failed")
        self.assertEqual(self.actions(), ["check"])
        self.wp.assert_not_called()

    def test_route_change_after_create_prevents_sending_credentials(self):
        self.configure()
        self.proves.side_effect = [True, False]
        self.start()
        self.drain()
        self.assertEqual((self.job()["state"], self.job()["step"]), ("failed", "bind"))
        self.wp.assert_not_called()
        self.assertFalse(self.app.content.sites("t"))
        self.assertNotIn(PASSWORD, str(self.job()))

    def test_job_cannot_take_over_another_clients_site_bound_while_waiting(self):
        self.configure()
        self.proves.return_value = False
        self.start()
        self.drain()
        self.assertEqual(self.job()["state"], "waiting")
        self.app.content.connect("second", dict(site="https://www." + DOMAIN, username="owner", password="old"))
        self.advance(60)
        self.drain()
        self.assertEqual(self.job()["state"], "failed")
        self.assertEqual(self.actions(), ["check", "route"])
        self.assertFalse(self.app.content.sites("t"))
        self.assertEqual(self.app.content.sites("second")[0]["site"], "https://www." + DOMAIN)

    def test_access_denied_leaves_no_local_site_and_only_explicit_retry_can_bind(self):
        self.configure()
        self.wp.side_effect = ValueError("無法確認發布權限")
        self.start()
        self.drain()
        failed = self.job()
        self.assertEqual((failed["state"], failed["step"]), ("failed", "bind"))
        self.assertFalse(self.app.content.sites("t"))
        self.advance(120)
        self.thread.assert_not_called()
        self.wp.side_effect = None
        self.post("vps_retry", job=failed["id"])
        self.drain()
        self.assertEqual(self.job()["state"], "done")
        self.assertEqual(len(self.app.content.sites("t")), 1)

    def test_timeout_and_explicit_retry_preserve_original_job_key(self):
        self.configure()
        self.resolves.return_value = False
        self.start()
        self.drain()
        first = self.ssh.call_args.kwargs["key"]
        self.advance(3600)
        self.drain()
        expired = self.job()
        self.assertEqual(expired["state"], "failed")
        self.assertIn("一小時", expired["detail"])
        self.advance(3600)
        self.thread.assert_not_called()
        self.resolves.return_value = True
        self.post("vps_retry", job=expired["id"])
        self.drain()
        self.assertEqual(self.job()["id"], expired["id"])
        self.assertEqual(self.job()["state"], "done")
        self.assertTrue(all(c.kwargs["key"] == first for c in self.ssh.call_args_list))

    def test_stop_keeps_existing_dns_and_cannot_resume_on_different_host(self):
        self.configure()
        self.resolves.return_value = False
        self.start()
        self.drain()
        jid = self.job()["id"]
        self.post("vps_stop", job=jid)
        self.advance(120)
        self.thread.assert_not_called()
        self.assertEqual(self.job()["state"], "stopped")
        self.ensure.assert_called_once_with(DOMAIN, IP, TOKEN)
        self.ssh.side_effect = None
        self.ssh.return_value = dict(HOST, ip="8.8.8.8")
        self.configure()
        with self.assertRaises(ValueError):
            self.post("vps_retry", job=jid)
        self.ssh.assert_not_called()

    def test_lost_worker_and_mismatched_private_grant_never_replay_pending_request(self):
        cfg = self.configure()
        self.start()
        conn = self.app.store.conn
        with conn:
            conn.execute("UPDATE provision_jobs SET state='running',step='create'")
        self.drain()
        self.advance(901)
        self.thread.assert_not_called()
        self.assertEqual(self.job()["state"], "failed")
        self.app.direct._save("deployment-" + cfg["profile"], dict(client="second", token=TOKEN, **cfg))
        self.post("vps_retry", job=self.job()["id"])
        self.drain()
        self.assertEqual(self.job()["state"], "failed")
        self.ssh.assert_not_called()
        self.ensure.assert_not_called()

    def test_unexpected_failure_is_redacted_and_next_domain_still_runs(self):
        self.configure()
        self.ensure.side_effect = [TimeoutError(TOKEN), "created"]
        self.start(DOMAIN + "\nnext.example")
        self.drain()
        jobs = {j["domain"]: j for j in self.queue.jobs("t")}
        self.assertEqual(jobs[DOMAIN]["state"], "failed")
        self.assertNotIn(TOKEN, str(jobs))
        self.assertEqual(jobs["next.example"]["state"], "done")
        self.wp.assert_called_once_with("https://next.example", "site-author", PASSWORD)
