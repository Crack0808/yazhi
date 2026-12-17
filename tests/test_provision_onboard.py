"""測試新註冊網域自動託管流程。全程使用本機模擬回覆。"""
from unittest.mock import call

from serpwatch import provision_godaddy as gd
from test_provision_queue import ProvisionCase, DOMAIN, IP, TOKEN

ACCOUNT = "a"*32
ZONE = "b"*32
OLD = ["ns11.domaincontrol.com", "ns12.domaincontrol.com"]
TARGET = ["emily.ns.cloudflare.com", "dan.ns.cloudflare.com"]
PAT = "mock-godaddy-pat"
ENROLL = dict(enroll="godaddy", cf_account=ACCOUNT, gd_key=PAT)


class OnboardTests(ProvisionCase):
    def setUp(self):
        super().setUp()
        self.cf = self.stub("provision_dns.verify_account")
        self.gd = self.stub("provision_godaddy.verify")
        self.read = self.stub("provision_godaddy.read", return_value=dict(domain=DOMAIN, ns=OLD, dnssec=None))
        self.validate = self.stub("provision_godaddy.validate_new", return_value=False)
        self.ns = self.stub("provision_godaddy.set_ns", return_value="")
        self.ds = self.stub("provision_delegation.no_ds")
        self.public = self.stub("provision_delegation.delegated", return_value=True)
        self.prepare = self.stub("provision_dns.prepare", return_value="created")
        self.existing = {}
        self.zone = self.stub("provision_dns.zone", side_effect=self.lookup)

    def lookup(self, domain, account, token, *, create=False):
        self.assertEqual(account, ACCOUNT)
        if create:
            self.assertFalse(self.existing)
            self.existing = dict(id=ZONE, status="pending", ns=TARGET)
        return self.existing.copy()

    def automatic(self, batch=DOMAIN):
        self.post("vps_start", batch=batch, owned="1", auto_ns="1")
        self.drain()

    def match(self, status="active"):
        self.read.return_value = dict(domain=DOMAIN, ns=TARGET[::-1], dnssec=None)
        self.existing = dict(id=ZONE, status=status, ns=TARGET)

    def test_grant_saved_privately_rotated_and_can_be_removed(self):
        with self.assertRaises(ValueError):
            self.configure(enroll="godaddy")
        self.configure(**ENROLL)
        self.cf.assert_called_once_with(ACCOUNT, TOKEN)
        self.gd.assert_called_once_with(PAT, "")
        self.assertNotIn(PAT, str(self.ssh.call_args_list))
        self.assertNotIn(PAT, "\n".join(self.app.store.conn.iterdump()))
        self.ns.assert_not_called()
        self.zone.assert_not_called()
        self.configure(enroll="godaddy", cf_token="other")
        self.cf.assert_called_with(ACCOUNT, "other")
        self.gd.assert_called_with(PAT, "")
        cfg = self.configure(enroll="existing")
        self.assertFalse(self.queue.enrolled(cfg))
        with self.assertRaises(ValueError):
            self.post("vps_start", batch=DOMAIN, owned="1", auto_ns="1")
        self.assertFalse(self.queue.jobs("t"))

    def test_legacy_jobs_never_gain_implicit_permission(self):
        self.configure(**ENROLL)
        self.ensure.side_effect = ValueError("區域不存在")
        self.start()
        self.drain()
        self.assertFalse(self.job()["delegation"])
        self.post("vps_retry", job=self.job()["id"], auto_ns="1")
        self.drain()
        self.read.assert_not_called()
        self.zone.assert_not_called()
        self.ns.assert_not_called()

    def test_queued_switch_waits_for_all_observers_and_rechecks_host(self):
        self.configure(**ENROLL)
        self.automatic()
        self.assertEqual(self.actions(), ["check"])
        self.assertEqual(self.job()["delegation"], "sent")
        self.assertEqual(self.job()["original_ns"].split(), OLD)
        self.assertEqual(self.job()["target_ns"].split(), sorted(TARGET))
        self.assertIn(call(DOMAIN, ACCOUNT, TOKEN, create=True), self.zone.call_args_list)
        self.assertEqual(self.prepare.call_args_list, [call(DOMAIN, IP, TOKEN, ZONE, dmarc=""),
                                                       call(DOMAIN, IP, TOKEN, ZONE, dmarc="", dry_run=True)])
        self.validate.assert_called_with(DOMAIN, dict(domain=DOMAIN, ns=OLD, dnssec=False), PAT, "")
        self.ns.assert_called_once_with(DOMAIN, TARGET, PAT, "")
        self.assertNotIn(PAT, str(self.ssh.call_args_list))
        self.ensure.assert_not_called()
        self.advance(299)
        self.thread.assert_not_called()
        self.advance(1)
        self.drain()
        self.assertIn("GoDaddy", self.job()["detail"])
        self.match("pending")
        self.advance(300)
        self.drain()
        self.assertIn("Cloudflare", self.job()["detail"])
        self.match()
        self.public.return_value = False
        self.advance(7200)
        self.drain()
        self.assertIn("公開 DNS", self.job()["detail"])
        self.assertEqual(self.job()["state"], "waiting")
        self.public.return_value = True
        self.resolves.return_value = False
        self.advance(300)
        self.drain()
        self.ensure.assert_called_once_with(DOMAIN, IP, TOKEN, zone_id=ZONE)
        self.assertEqual((self.job()["step"], self.job()["state"]), ("resolve", "waiting"))
        self.resolves.return_value = True
        self.advance(60)
        self.drain()
        self.assertEqual(self.job()["state"], "done")
        self.assertEqual(self.actions(), ["check", "check", "route", "create"])
        self.assertEqual(self.ns.call_count, 1)
        self.assertEqual(self.prepare.call_count, 2)
        self.assertEqual(self.wp.call_count, 1)
        self.assertNotIn(PAT, str(self.job()))

    def test_existing_correct_nameservers_never_switch(self):
        self.configure(**ENROLL)
        self.match()
        self.automatic()
        self.assertEqual(self.job()["state"], "done")
        self.validate.assert_not_called()
        self.ds.assert_not_called()
        self.prepare.assert_not_called()
        self.ns.assert_not_called()
        self.ensure.assert_called_once_with(DOMAIN, IP, TOKEN, zone_id=ZONE)

    def test_protect_mail_ds_and_active_zone_keep_processing_batch(self):
        self.configure(**ENROLL)
        self.validate.side_effect = [ValueError("MX"), None, None]
        self.ds.side_effect = [None, ValueError("DNSSEC"), None, None]
        self.automatic("mail.example\nprotected.example\nnew.example")
        jobs = {j["domain"]: j for j in self.queue.jobs("t")}
        self.assertEqual(jobs["mail.example"]["detail"], "MX")
        self.assertEqual(jobs["protected.example"]["detail"], "DNSSEC")
        self.assertEqual(jobs["new.example"]["state"], "waiting")
        self.ns.assert_called_once_with("new.example", TARGET, PAT, "")
        self.prepare.assert_called_with("new.example", IP, TOKEN, ZONE, dmarc="", dry_run=True)

    def test_go_daddy_dnssec_true_never_cleared(self):
        self.configure(**ENROLL)
        self.read.return_value["dnssec"] = True
        self.automatic()
        self.assertIn("DNSSEC", self.job()["detail"])
        self.ds.assert_not_called()
        self.assertFalse(self.existing)
        self.ns.assert_not_called()

    def test_current_ns_cannot_change_while_zone_is_created(self):
        self.configure(**ENROLL)
        self.read.side_effect = [self.read.return_value, dict(domain=DOMAIN, ns=TARGET, dnssec=False)]
        self.automatic()
        self.assertEqual(self.job()["state"], "failed")
        self.ns.assert_not_called()

    def test_unknown_outcome_or_stop_cannot_issue_second_write_even_after_retry(self):
        self.configure(**ENROLL)
        self.ns.side_effect = TimeoutError(PAT)
        self.automatic()
        self.assertNotIn(PAT, str(self.job()))
        self.assertEqual(self.job()["delegation"], "submitting")
        self.advance(48 * 3600)
        self.drain()
        self.assertEqual(self.job()["state"], "failed")
        self.assertIn("48 小時", self.job()["detail"])
        jid = self.job()["id"]
        self.post("vps_retry", job=jid)
        self.drain()
        self.assertEqual(self.job()["state"], "waiting")
        self.post("vps_stop", job=jid)
        self.configure(**dict(ENROLL, cf_account="f"*32))
        with self.assertRaisesRegex(ValueError, "帳戶"):
            self.post("vps_retry", job=jid)
        self.configure(**ENROLL)
        self.match()
        self.post("vps_retry", job=jid)
        self.drain()
        self.assertEqual(self.job()["state"], "done")
        self.assertEqual(self.ns.call_count, 1)

    def test_explicit_refusal_allows_user_retry_with_recheck(self):
        self.configure(**ENROLL)
        self.ns.side_effect = [gd.Rejected("授權失敗"), ""]
        self.automatic()
        self.assertEqual(self.job()["delegation"], "rejected")
        self.post("vps_retry", job=self.job()["id"])
        self.drain()
        self.assertEqual(self.job()["state"], "waiting")
        self.assertEqual(self.ns.call_count, 2)
        self.assertEqual(self.prepare.call_count, 4)

    def test_cannot_reassign_existing_active_zone_or_follow_new_zone_id(self):
        self.configure(**ENROLL)
        self.existing = dict(id=ZONE, status="active", ns=TARGET)
        self.automatic()
        self.assertEqual(self.job()["state"], "failed")
        self.ns.assert_not_called()
        self.existing["status"] = "pending"
        self.post("vps_retry", job=self.job()["id"])
        self.drain()
        self.assertEqual(self.job()["state"], "waiting")
        self.match()
        self.existing["id"] = "c"*32
        self.advance(300)
        self.drain()
        self.assertEqual(self.job()["state"], "failed")
        self.ensure.assert_not_called()
        self.assertEqual(self.ns.call_count, 1)


    def test_final_zone_inventory_must_match_before_switch(self):
        self.configure(**ENROLL)
        self.validate.return_value = True
        self.prepare.side_effect = ["created", ValueError("新增了 MX")]
        self.automatic()
        self.prepare.assert_called_with(DOMAIN, IP, TOKEN, ZONE, dmarc=gd.DEFAULT_DMARC, dry_run=True)
        self.assertEqual(self.job()["state"], "failed")
        self.ns.assert_not_called()

    def test_stale_worker_stops_if_claim_changes_before_ns_write(self):
        self.configure(**ENROLL)
        def taken_over(*a, **kw):
            if kw.get("dry_run"):
                with self.queue.conn:
                    self.queue.conn.execute("UPDATE provision_delegations SET claim='different-worker'")
        self.prepare.side_effect = taken_over
        self.automatic()
        self.assertEqual(self.job()["state"], "running")
        self.assertEqual(self.job()["delegation"], "new")
        self.ns.assert_not_called()

    def test_dns_only_failure_needs_separate_authorization_to_change_mode(self):
        self.configure(**ENROLL)
        self.ensure.side_effect = ValueError("區域不存在")
        self.start()
        self.drain()
        jid = self.job()["id"]
        with self.assertRaises(ValueError):
            self.post("vps_retry_ns", job=jid)
        self.ns.assert_not_called()
        self.post("vps_retry_ns", job=jid, auto_ns="1")
        self.drain()
        self.assertEqual(self.job()["id"], jid)
        self.assertEqual(self.job()["state"], "waiting")
        self.ns.assert_called_once()

    def test_pending_and_rate_limit_only_retry_reads_then_failed_operation_stops(self):
        self.configure(**ENROLL)
        self.ns.return_value = "12345678-1234-1234-1234-123456789012"
        op = self.stub("provision_godaddy.operation", side_effect=["EXECUTING", "FAILED"])
        self.automatic()
        old = self.read.return_value
        self.read.side_effect = [gd.Pending(), gd.ReadUnavailable(), old, old]
        for _ in range(3):
            self.advance(300)
            self.drain()
            self.assertEqual(self.job()["state"], "waiting")
        self.advance(300)
        self.drain()
        op.assert_called_with(DOMAIN, self.ns.return_value, PAT, "")
        self.assertEqual((self.job()["state"], self.job()["delegation"]), ("failed", "rejected"))
        self.ns.assert_called_once()

    def test_cloudflare_initializing_never_issues_another_create(self):
        from serpwatch.provision_dns import Initializing
        self.configure(**ENROLL)
        zone = dict(id=ZONE, status="pending", ns=TARGET)
        self.zone.side_effect = [{}, Initializing(), {}, zone, zone]
        self.automatic()
        self.assertEqual(self.job()["delegation"], "initializing")
        self.advance(300)
        self.drain()
        self.ns.assert_not_called()
        self.advance(300)
        self.drain()
        self.assertEqual(sum(bool(c.kwargs.get("create")) for c in self.zone.call_args_list), 1)
        self.ns.assert_called_once()


    def test_receipt_without_identity_does_not_replay_or_prevent_later_confirmation(self):
        self.configure(**ENROLL)
        self.ns.return_value = "12345678-1234-1234-1234-123456789012"
        self.stub("provision_godaddy.operation", side_effect=ValueError("unknown operation"))
        self.automatic()
        self.advance(300)
        self.drain()
        self.assertEqual(self.job()["state"], "waiting")
        self.match()
        self.advance(300)
        self.drain()
        self.assertEqual(self.job()["state"], "done")
        self.ns.assert_called_once()

