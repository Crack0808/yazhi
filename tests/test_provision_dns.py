"""模擬 Cloudflare 區域與 DNS 紀錄，所有查詢與寫入均離線。"""
import unittest
from unittest.mock import patch

from serpwatch import provision_dns as dns
from serpwatch.direct_http import APIError

ROOT = "https://api.cloudflare.com/client/v4/zones"
DOMAIN = "example.com"
IP = "8.8.8.8"
TOKEN = "fake-secret-token"
ZONE = {"id": "a" * 32, "name": DOMAIN, "status": "active", "type": "full"}
RECORD = {"id": "b" * 32, "name": DOMAIN, "type": "A", "content": IP, "proxied": False}
ENDPOINT = ROOT + "/" + ZONE["id"] + "/dns_records"
ACCOUNT = "c" * 32
ZONE_URL = ROOT + "/" + ZONE["id"]
NS = ["bob.ns.cloudflare.com", "lola.ns.cloudflare.com"]
PENDING = dict(ZONE, account={"id": ACCOUNT}, status="pending", name_servers=NS,
               original_name_servers=["previous.example", "old.example"])
DMARC = "v=DMARC1; p=quarantine; adkim=r; aspf=r; rua=mailto:dmarc_rua@onsecureserver.net;"
TXT = {"id": "d" * 32, "type": "TXT", "name": "_dmarc." + DOMAIN, "content": '"' + DMARC + '"',
       "zone_id": ZONE["id"], "zone_name": DOMAIN}


def reply(result):
    return {"success": True, "errors": [], "result": result}


def page(*rows, **info):
    fields = {"page": 1, "per_page": 5, "total_pages": int(bool(rows)), "count": len(rows), "total_count": len(rows)}
    return dict(reply(list(rows)), result_info=dict(fields, **info))


class CloudflareTests(unittest.TestCase):
    def setUp(self):
        http = patch.object(dns, "request")
        self.http = http.start()
        self.addCleanup(http.stop)

    def responses(self, *responses):
        self.http.reset_mock()
        self.http.side_effect = [r if isinstance(r, Exception) else (r, {}) for r in responses]

    def fails(self, *responses, writes=0, dry_run=False):
        self.responses(*responses)
        with self.assertRaises(ValueError) as error:
            dns.ensure(DOMAIN, IP, TOKEN, dry_run=dry_run)
        self.assertNotIn(TOKEN, str(error.exception))
        self.assertEqual([c.args[0] for c in self.http.call_args_list],
                         ["GET"] * (len(responses) - writes) + ["POST"] * writes)

    def test_token_check_only_reads_one_page(self):
        self.responses(page(*([ZONE] * 5), total_count=14, total_pages=3))
        self.assertIsNone(dns.verify(TOKEN))
        self.http.assert_called_once_with("GET", ROOT, token=TOKEN, params={"page": 1, "per_page": 5}, timeout=15)
        for data in (APIError(401, {"error": TOKEN}), dict(page(), success=False), {}, reply({})):
            self.responses(data)
            with self.assertRaises(ValueError) as error:
                dns.verify(TOKEN)
            self.assertNotIn(TOKEN, str(error.exception))

    def test_bad_inputs_never_connect(self):
        self.assertEqual(dns.validate_ip(" 8.8.8.8 "), IP)
        for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.5.7", "198.18.0.1",
                   "192.0.0.8", "192.88.99.2", "192.0.2.1", "224.5.5.5", "240.0.0.2", "8.08.8.8",
                   "8.8.8.8/24", "8.8.8.8:80", "2606:4700:4700::1111", "example.com", "", 12345, None):
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                dns.ensure(DOMAIN, ip, TOKEN)
        for token in ("", None, TOKEN + "\r\nX: foo", "Bearer " + TOKEN):
            with self.assertRaises(ValueError):
                dns.verify(token)
        with self.assertRaises(ValueError):
            dns.ensure("https://example.com", IP, TOKEN)
        with self.assertRaises(ValueError):
            dns.ensure(DOMAIN, IP, TOKEN, dry_run=None)
        self.http.assert_not_called()

    def test_only_create_one_dns_only_apex_record_and_idempotent_rerun(self):
        mail = dict(RECORD, type="MX", content="mail.example.com", id="f" * 32)
        self.responses(page(ZONE), page(mail), reply(RECORD), page(ZONE), page(mail, RECORD))
        self.assertEqual(dns.ensure("EXAMPLE.COM.", IP, TOKEN), "created")
        self.assertEqual(dns.ensure(DOMAIN, IP, TOKEN), "exists")
        calls = self.http.call_args_list
        self.assertEqual([c.args for c in calls],
                         [("GET", ROOT), ("GET", ENDPOINT), ("POST", ENDPOINT), ("GET", ROOT), ("GET", ENDPOINT)])
        self.assertTrue(all(c.kwargs["token"] == TOKEN for c in calls))
        self.assertTrue(all(c.kwargs["params"]["name"] == DOMAIN for c in calls if c.args[0] == "GET"))
        self.assertEqual(calls[2].kwargs["json_body"],
                         {"type": "A", "name": DOMAIN, "content": IP, "proxied": False, "ttl": 1})

    def test_dry_run_checks_whole_zone_without_writes(self):
        name = "xn--fsqu00a.com"
        zone = dict(ZONE, name=name)
        self.responses(page(zone), page(total_pages=1), page(zone), page(dict(RECORD, name=name)))
        self.assertEqual(dns.ensure("例子.com", IP, TOKEN, dry_run=True), "missing")
        self.assertEqual(dns.ensure("例子.com", IP, TOKEN, dry_run=True), "exists")
        for c in self.http.call_args_list:
            self.assertEqual(c.args[0], "GET")
            self.assertEqual(c.kwargs["params"]["name"], name)

    def test_only_one_exact_active_full_zone(self):
        for data in (page(), page(ZONE, ZONE), page(dict(ZONE, name="other.example")),
                     page(dict(ZONE, status="pending")), page(dict(ZONE, id="../other/path")),
                     page(dict(ZONE, type="partial")), page(dict(ZONE, type="secondary")), page({})):
            self.fails(data)

    def test_conflicts_include_records_after_an_existing_a(self):
        for values in (dict(type="AAAA"), dict(type="CNAME"), dict(type="NS"), dict(type=None),
                       dict(type="unknown"), dict(content="1.1.1.1"), dict(proxied=True), dict(proxied=None),
                       dict(private_routing=True), dict(zone_id="f" * 32), dict(name="www.example.com")):
            record = dict(RECORD, id="c" * 32, **values)
            self.fails(page(ZONE), page(RECORD, record))
            self.fails(page(ZONE), page(record), dry_run=True)

    def test_incomplete_record_or_zone_lists_never_trigger_writes(self):
        for data in (None, {}, reply([]), dict(page(), success=1), dict(page(), errors=[{"message": TOKEN}]),
                     page(None), page(page=2), page(count=1), page(per_page=0), page(total_pages=3),
                     page(total_count=True), page(total_count=3), page(cursor="secret"),
                     page(RECORD, per_page=1, total_pages=2, total_count=2)):
            self.fails(data)
            self.fails(page(ZONE), data)

    def test_inconclusive_write_fails_without_retry_or_disclosure(self):
        for response in (APIError(403), APIError(429), APIError(503, {"message": TOKEN}),
                         OSError(TOKEN), ValueError(TOKEN), TimeoutError(TOKEN), {}, reply(None),
                         dict(reply(RECORD), success=False), reply(dict(RECORD, id=None)),
                         reply(dict(RECORD, name="other.example")), reply(dict(RECORD, proxied=True)),
                         reply(dict(RECORD, content="1.1.1.1"))):
            self.fails(page(ZONE), page(), response, writes=1)

    def test_verify_account_prefers_visible_zones_and_checks_an_empty_account_directly(self):
        self.responses(page(PENDING))
        self.assertIsNone(dns.verify_account(ACCOUNT.upper(), TOKEN))
        self.http.assert_called_once_with("GET", ROOT, token=TOKEN, timeout=15,
                                          params={"account.id": ACCOUNT, "page": 1, "per_page": 5})
        for total_pages in (0, 1):
            self.responses(page(total_pages=total_pages), reply({"id": ACCOUNT}))
            self.assertIsNone(dns.verify_account(ACCOUNT, TOKEN))
            self.assertEqual(self.http.call_args.args, ("GET", "https://api.cloudflare.com/client/v4/accounts/" + ACCOUNT))
        for replies in ((page(PENDING, dict(PENDING, account={"id": "f" * 32})),),
                        (page(ZONE),), (page(), reply({"id": "f" * 32})), (page(), APIError(403, {"message": TOKEN}))):
            self.responses(*replies)
            with self.assertRaises(ValueError) as raised:
                dns.verify_account(ACCOUNT, TOKEN)
            self.assertNotIn(TOKEN, str(raised.exception))
            self.assertTrue(all(c.args[0] == "GET" for c in self.http.call_args_list))

    def test_invalid_account_zone_ids_and_non_boolean_create_never_connect(self):
        for invalid in (None, False, [], "", " " + ACCOUNT, "z" * 32, "../another", "a" * 33):
            with self.assertRaises(ValueError):
                dns.verify_account(invalid, TOKEN)
            with self.assertRaises(ValueError):
                dns.zone(DOMAIN, invalid, TOKEN, create=True)
            with self.assertRaises(ValueError):
                dns.prepare(DOMAIN, IP, TOKEN, invalid)
            if invalid != "":
                with self.assertRaises(ValueError):
                    dns.ensure(DOMAIN, IP, TOKEN, zone_id=invalid)
        for value in (1, "true", "false", None):
            with self.assertRaises(ValueError):
                dns.zone(DOMAIN, ACCOUNT, TOKEN, create=value)
        self.http.assert_not_called()

    def test_zone_only_created_on_explicit_request_and_no_dns_scan_or_import(self):
        self.responses(page())
        self.assertEqual(dns.zone(DOMAIN, ACCOUNT, TOKEN), {})
        self.assertEqual(self.http.call_count, 1)
        self.responses(page(), reply(PENDING))
        self.assertEqual(dns.zone("EXAMPLE.COM.", ACCOUNT, TOKEN, create=True),
                         {"id": ZONE["id"], "status": "pending", "ns": NS})
        query, create = self.http.call_args_list
        self.assertEqual(query.args, ("GET", ROOT))
        self.assertEqual(query.kwargs["params"]["name"], DOMAIN)
        self.assertEqual(create.args, ("POST", ROOT))
        self.assertEqual(create.kwargs["json_body"], {"account": {"id": ACCOUNT}, "name": DOMAIN, "type": "full"})
        self.assertEqual(create.kwargs["token"], TOKEN)
        self.assertEqual(create.kwargs["timeout"], 15)

    def test_creation_permissions_and_initializing_are_actionable_without_more_writes(self):
        self.responses(page(), APIError(404))
        with self.assertRaisesRegex(ValueError, "帳戶設定讀取"):
            dns.verify_account(ACCOUNT, TOKEN)
        for error, hint in ((APIError(403), "所有區域"), (reply(dict(PENDING, status="initializing")), "初始化")):
            self.responses(page(), error)
            with self.assertRaisesRegex(ValueError, hint):
                dns.zone(DOMAIN, ACCOUNT, TOKEN, create=True)
            self.assertEqual([c.args for c in self.http.call_args_list], [("GET", ROOT), ("POST", ROOT)])

    def test_initializing_is_distinct_from_rejected_and_can_be_polled(self):
        row = dict(PENDING, status="initializing", name_servers=[])
        self.responses(page(row), page(), reply(row), reply(row), reply(row))
        with self.assertRaises(dns.Initializing):
            dns.zone(DOMAIN, ACCOUNT, TOKEN)
        with self.assertRaises(dns.Initializing):
            dns.zone(DOMAIN, ACCOUNT, TOKEN, create=True)
        with self.assertRaises(dns.Initializing):
            dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"])
        with self.assertRaises(dns.Initializing):
            dns.ensure(DOMAIN, IP, TOKEN, zone_id=ZONE["id"])
        self.assertEqual([c.args[0] for c in self.http.call_args_list], ["GET", "GET", "POST", "GET", "GET"])

    def test_zone_reuses_active_and_pending_without_taking_original_nameservers(self):
        for status, ns in (("active", ["Bob.NS.Cloudflare.COM.", NS[1]]), ("pending", NS),
                           ("active", ["red.foundationdns.com", "red.foundationdns.net", "red.foundationdns.org"])):
            self.responses(page(dict(PENDING, status=status, name_servers=ns)))
            self.assertEqual(dns.zone(DOMAIN, ACCOUNT, TOKEN, create=True), {
                "id": ZONE["id"], "status": status, "ns": [s.lower().rstrip(".") for s in ns]})
            self.assertEqual([c.args[0] for c in self.http.call_args_list], ["GET"])

    def test_invalid_assigned_nameservers_stop_even_with_valid_original_servers(self):
        for ns in (None, [], [NS[0]], [NS[0], NS[0].upper() + "."], [NS[0], None], [NS[0], ".ns.cloudflare.com"],
                   [NS[0], "bad..ns.cloudflare.com"], [NS[0], "fake.ns.cloudflare.com.invalid"],
                   [NS[0], "fake.evil.ns.cloudflare.com"], [NS[0], "ns2.other.example"],
                   [NS[0], "a.foundationdns.com"], [NS[0], NS[1], "third.ns.cloudflare.com"],
                   ["red.foundationdns.com", "blue.foundationdns.net", "green.foundationdns.net"]):
            self.responses(page(dict(PENDING, name_servers=ns, original_name_servers=NS)))
            with self.subTest(ns=ns), self.assertRaises(ValueError):
                dns.zone(DOMAIN, ACCOUNT, TOKEN, create=True)
            self.assertEqual(self.http.call_count, 1)

    def test_bad_zone_results_and_uncertain_creation_never_retry_or_leak(self):
        for changes in ({"account": None}, {"account": {"id": "f" * 32}}, {"status": "initializing"},
                        {"name": "other.example"}, {"type": "partial"}, {"id": "../../"},
                        {"vanity_name_servers": ["custom.example"]}):
            row = dict(PENDING, **changes)
            for responses in ((page(row),), (page(), reply(row))):
                self.responses(*responses)
                with self.assertRaises(ValueError):
                    dns.zone(DOMAIN, ACCOUNT, TOKEN, create=True)
                self.assertEqual(self.http.call_count, len(responses))
        for responses in ((page(PENDING, PENDING),), (page(total_count=1),), (page(), APIError(403)),
                          (page(), TimeoutError(TOKEN)), (page(), reply(None)), (page(), {"errors": [TOKEN]})):
            self.responses(*responses)
            with self.assertRaises(ValueError) as error:
                dns.zone(DOMAIN, ACCOUNT, TOKEN, create=True)
            self.assertNotIn(TOKEN, str(error.exception))
            self.assertEqual(self.http.call_count, len(responses))

    def test_prepare_reads_unfiltered_zone_before_and_after_single_a_write(self):
        self.responses(reply(PENDING), page(), reply(RECORD), page(RECORD))
        self.assertEqual(dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"]), "created")
        self.assertEqual([c.args for c in self.http.call_args_list],
                         [("GET", ZONE_URL), ("GET", ENDPOINT), ("POST", ENDPOINT), ("GET", ENDPOINT)])
        for c in (self.http.call_args_list[1], self.http.call_args_list[3]):
            self.assertEqual(c.kwargs["params"], {"page": 1, "per_page": 100})
        self.assertEqual(self.http.call_args_list[2].kwargs["json_body"],
                         {"type": "A", "name": DOMAIN, "content": IP, "proxied": False, "ttl": 1})
        self.responses(reply(PENDING), page(RECORD))
        self.assertEqual(dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"]), "exists")
        self.assertEqual([c.args[0] for c in self.http.call_args_list], ["GET", "GET"])

    def test_prepare_refuses_other_records_before_or_after_creation(self):
        mail = dict(RECORD, id="d" * 32, name="mail." + DOMAIN, type="MX", content="other.example")
        for records in (page(RECORD, mail), page(mail), page(RECORD, RECORD), page(dict(RECORD, proxied=True)),
                        page(dict(RECORD, content="8.8.4.4")), page(dict(RECORD, type="TXT")), page(total_count=1)):
            self.responses(reply(PENDING), records)
            with self.assertRaises(ValueError):
                dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"])
            self.assertEqual([c.args[0] for c in self.http.call_args_list], ["GET", "GET"])
        for records in (page(), page(RECORD, mail), page(dict(RECORD, id="d" * 32)), APIError(429)):
            self.responses(reply(PENDING), page(), reply(RECORD), records)
            with self.assertRaises(ValueError):
                dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"])
            self.assertEqual([c.args[0] for c in self.http.call_args_list], ["GET", "GET", "POST", "GET"])

    def test_prepare_copies_only_the_default_dmarc_and_checks_the_complete_zone(self):
        self.assertEqual(dns.DEFAULT_DMARC, DMARC)
        self.responses(reply(PENDING), page(), reply(RECORD), reply(TXT), page(dict(TXT, content=DMARC), RECORD))
        self.assertEqual(dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dmarc=DMARC), "created")
        calls = self.http.call_args_list
        self.assertEqual([c.args for c in calls], [("GET", ZONE_URL), ("GET", ENDPOINT), ("POST", ENDPOINT),
                                                   ("POST", ENDPOINT), ("GET", ENDPOINT)])
        self.assertEqual(calls[3].kwargs["json_body"], {"type": "TXT", "name": "_dmarc.example.com",
                                                        "content": '"' + DMARC + '"', "ttl": 1})
        for content in (DMARC, TXT["content"]):
            self.responses(reply(PENDING), page(RECORD, dict(TXT, content=content)))
            self.assertEqual(dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dmarc=DMARC, dry_run=True), "exists")
            self.assertEqual([c.args[0] for c in self.http.call_args_list], ["GET", "GET"])

    def test_retry_after_partial_write_adds_only_the_missing_record(self):
        self.responses(reply(PENDING), page(), reply(RECORD), TimeoutError(TOKEN))
        with self.assertRaises(ValueError) as failure:
            dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dmarc=DMARC)
        self.assertNotIn(TOKEN, str(failure.exception))
        for present, missing in ((RECORD, TXT), (TXT, RECORD)):
            self.responses(reply(PENDING), page(present), reply(missing), page(RECORD, TXT))
            self.assertEqual(dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dmarc=DMARC), "created")
            writes = [c.kwargs["json_body"] for c in self.http.call_args_list if c.args[0] != "GET"]
            self.assertEqual([rec["type"] for rec in writes], [missing["type"]])

    def test_prepare_dry_run_never_repairs_a_missing_or_extra_record(self):
        for dmarc, rows in (("", []), (DMARC, []), (DMARC, [RECORD]), (DMARC, [TXT]), ("", [RECORD, TXT]),
                            (DMARC, [RECORD, TXT, TXT]), (DMARC, [RECORD, TXT, dict(RECORD, type="MX")])):
            self.responses(reply(PENDING), page(*rows))
            with self.assertRaises(ValueError):
                dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dmarc=dmarc, dry_run=True)
            self.assertEqual([c.args[0] for c in self.http.call_args_list], ["GET", "GET"])
        self.responses(reply(PENDING), page(RECORD))
        self.assertEqual(dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dry_run=True), "exists")

    def test_dmarc_conflicts_never_overwritten_even_when_a_is_missing(self):
        for changes in (dict(type="CNAME"), dict(name="_dmarc.other.example"), dict(proxied=True),
                        dict(zone_name="other.example"), dict(zone_id="e" * 32), dict(content="v=DMARC1; p=none;"),
                        dict(content='"' + DMARC), dict(content=TXT["content"] + ' "partial"'),
                        dict(content=DMARC.replace("onsecureserver.net", "other.example"))):
            self.responses(reply(PENDING), page(dict(TXT, **changes)))
            with self.assertRaises(ValueError):
                dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dmarc=DMARC)
            self.assertEqual([c.args[0] for c in self.http.call_args_list], ["GET", "GET"])
        for invalid in (True, None, [], TXT["content"], DMARC + "\n", "v=DMARC1; p=none;"):
            self.responses()
            with self.assertRaises(ValueError):
                dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dmarc=invalid)
            self.http.assert_not_called()

    def test_dmarc_receipt_and_final_reread_must_confirm_the_same_record(self):
        for responses in ((reply(dict(TXT, content=TOKEN)),), (reply(TXT), page(RECORD)),
                          (reply(TXT), page(RECORD, dict(TXT, id="e" * 32))),
                          (reply(TXT), page(RECORD, dict(TXT, content="v=DMARC1; p=none;")))):
            self.responses(reply(PENDING), page(RECORD), *responses)
            with self.assertRaises(ValueError) as raised:
                dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"], dmarc=DMARC)
            self.assertNotIn(TOKEN, str(raised.exception))
            self.assertEqual([c.args[0] for c in self.http.call_args_list].count("POST"), 1)

    def test_pinned_zone_requires_exact_name_id_type_and_status(self):
        for change in ({"id": "f" * 32}, {"name": "other.example"}, {"type": "partial"}, {"status": "deleted"}):
            self.responses(reply(dict(PENDING, **change)))
            with self.assertRaises(ValueError):
                dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"])
            self.responses(reply(dict(ZONE, **change)))
            with self.assertRaises(ValueError):
                dns.ensure(DOMAIN, IP, TOKEN, zone_id=ZONE["id"])
        self.responses(reply(dict(PENDING, status="active")))
        with self.assertRaises(ValueError):
            dns.prepare(DOMAIN, IP, TOKEN, ZONE["id"])
        self.responses(reply(PENDING))
        with self.assertRaises(ValueError):
            dns.ensure(DOMAIN, IP, TOKEN, zone_id=ZONE["id"])
        self.responses(reply(ZONE), page(RECORD))
        self.assertEqual(dns.ensure(DOMAIN, IP, TOKEN, dry_run=True, zone_id=ZONE["id"]), "exists")
        self.assertEqual([c.args for c in self.http.call_args_list], [("GET", ZONE_URL), ("GET", ENDPOINT)])


if __name__ == "__main__":
    unittest.main()
