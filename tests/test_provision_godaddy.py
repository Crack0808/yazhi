"""以模擬 HTTPS 回覆驗證 GoDaddy 的帳戶範圍、空站檢查及單次 NS 變更。"""
import json
import unittest
from unittest.mock import Mock, patch

from serpwatch import provision_godaddy as gd


DOMAIN = "journal.example"
KEY = "mock-developer-key"
SECRET = "mock-private-secret"
DEFAULT_NS = ["ns01.domaincontrol.com", "ns02.domaincontrol.com"]
NS = ["aaron.ns.cloudflare.com", "sue.ns.cloudflare.com"]
ADVANCED = ["red.foundationdns.org", "blue.foundationdns.com", "green.foundationdns.net"]
DETAIL = dict(domain=DOMAIN, status="ACTIVE", nameServers=DEFAULT_NS)
NEW = dict(domain=DOMAIN, dnssec=False, ns=DEFAULT_NS)
OP = dict(operationId="12345678-1111-4321-9876-0123456789ab", type="UPDATE_NAMESERVERS",
          status="CONFIRMED", domain=DOMAIN)
DEFAULT_RECORDS = [
    dict(type="A", name="@", data="Parked"),
    dict(type="CNAME", name="www", data=DOMAIN + "."),
    dict(type="CNAME", name="_domainconnect", data="_domainconnect.gd.domaincontrol.com."),
    dict(type="SOA", name="@", data=DEFAULT_NS[0] + ". dns.jomax.net. 1 7200 3600 86400 3600"),
    *(dict(type="NS", name="@", data=ns + ".") for ns in DEFAULT_NS),
]


def page(rows, **updates):
    return {**dict(items=rows, totalPages=1, totalItems=len(rows), links=[]), **updates}


def reply(data, status=200):
    response = Mock(status=status)
    response.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()
    return response


class GoDaddyTests(unittest.TestCase):
    def setUp(self):
        mock = patch("serpwatch.provision_godaddy.http.client.HTTPSConnection")
        self.https = mock.start()
        self.addCleanup(mock.stop)
        self.conn = self.https.return_value

    def responses(self, *values):
        self.https.reset_mock()
        self.conn.getresponse.side_effect = values

    def request(self, method, path, secret=""):
        self.https.assert_called_once_with("api.godaddy.com", timeout=15)
        self.conn.request.assert_called_once()
        self.assertEqual(self.conn.request.call_args.args, (method, path))
        kwargs = self.conn.request.call_args.kwargs
        auth = f"sso-key {KEY}:{secret}" if secret else f"Bearer {KEY}"
        self.assertEqual(kwargs["headers"]["Authorization"], auth)
        self.assertNotIn("X-Shopper-Id", kwargs["headers"])
        self.conn.close.assert_called_once()
        return kwargs

    def test_verify_reads_only_one_summary_for_pat_or_legacy_key_pair(self):
        self.responses(reply({"items": [{"domain": DOMAIN}]}))
        self.assertIsNone(gd.verify(KEY, ""))
        self.assertIsNone(self.request("GET", "/v3/domains/domain-names?pageSize=1")["body"])
        self.responses(reply([]))
        self.assertIsNone(gd.verify(KEY, SECRET))
        self.request("GET", "/v1/domains?limit=1", SECRET)
        for obj in ({}, {"items": [None]}, {"items": [], "code": "error"}, []):
            self.responses(reply(obj))
            with self.assertRaises(ValueError):
                gd.verify(KEY, "")

    def test_invalid_credentials_domains_and_targets_never_connect(self):
        for key, secret in [("", SECRET), (KEY, None), ("a:b", SECRET), (KEY, SECRET + "\r\nInjected: 1"),
                            (KEY + " bad", ""), (None, SECRET)]:
            with self.assertRaises(ValueError):
                gd.verify(key, secret)
        for domain in ("https://other.example", "../journal.example", "127.0.0.1", DOMAIN + "/forward"):
            with self.assertRaises(ValueError):
                gd.set_ns(domain, NS, KEY, "")
        for names in [[], NS[:1], NS + ADVANCED[:1], [NS[0], NS[0].upper()], DEFAULT_NS,
                      [NS[0], "a.ns.cloudflare.com.fake"], ["a.b.ns.cloudflare.com", NS[1]],
                      [ADVANCED[0], ADVANCED[1], "new.foundationdns.org"], ADVANCED[:2]]:
            with self.assertRaises(ValueError):
                gd.set_ns(DOMAIN, names, KEY, SECRET)
        self.https.assert_not_called()

    def test_read_checks_exact_registered_domain_and_returns_no_contacts_or_transfer_code(self):
        self.responses(reply(dict(DETAIL, authCode=SECRET, contactAdmin=dict(email="test@example.com"),
                                  expires="2099-01-01T00:00:00.123456789Z")))
        self.assertEqual(gd.read(DOMAIN.upper() + ".", KEY, SECRET), dict(NEW, dnssec=None))
        self.request("GET", "/v1/domains/" + DOMAIN, SECRET)
        self.responses(reply(dict(DETAIL, nameServers=[x.upper() + "." for x in NS], dnssecRecords=[{}])))
        self.assertEqual(gd.read(DOMAIN, KEY, ""), dict(NEW, dnssec=True, ns=NS))
        self.request("GET", "/v3/domains/domain-names/" + DOMAIN)
        for change in (dict(domain="other.example"), dict(status="PENDING_DNS"), dict(holdRegistrar=True),
                       dict(registryStatusCodes=["SERVER_UPDATE_PROHIBITED"]), dict(status="EXPIRED"),
                       dict(expiresAt="2001-01-01T00:00:00Z"), dict(expires="not-a-date"),
                       dict(registryStatusCodes=["UNKNOWN"]),
                       dict(nameServers=[]), dict(nameServers=["a.example", "a.example"]),
                       dict(dnssecRecords="false")):
            self.responses(reply(dict(DETAIL, **change)))
            with self.assertRaises(ValueError):
                gd.read(DOMAIN, KEY, "")

    def test_only_explicit_changes_in_progress_are_pending(self):
        for change in (dict(status="PENDING_DNS"), dict(status="PENDING_UPDATE_DNS"),
                       dict(actions=["DOMAIN_UPDATE_NAME_SERVERS"]),
                       dict(status="PENDING_UPDATE_API_RESPONSE"),
                       dict(registryStatusCodes=["CLIENT_TRANSFER_PROHIBITED", "PENDING_UPDATE"])):
            self.responses(reply(dict(DETAIL, **change)))
            with self.subTest(change=change), self.assertRaises(gd.Pending):
                gd.read(DOMAIN, KEY, SECRET)
        for change in (dict(status="PENDING_TRANSFER"), dict(status="PENDING_FAILED_DNS"),
                       dict(status="PENDING_UPDATE_DNS_SECURITY"), dict(status="PENDING_UPDATE", holdRegistrar=True),
                       dict(status="EXPIRED", registryStatusCodes=["PENDING_UPDATE"]),
                       dict(registryStatusCodes=["PENDING_UPDATE", "CLIENT_HOLD"])):
            self.responses(reply(dict(DETAIL, **change)))
            with self.subTest(change=change), self.assertRaises(ValueError) as exc:
                gd.read(DOMAIN, KEY, SECRET)
            self.assertNotIsInstance(exc.exception, gd.Pending)

    def test_unknown_dnssec_custom_nameservers_and_wrong_record_stop_before_zone_read(self):
        for change in (dict(dnssec=True), dict(dnssec=None), dict(dnssec=0), dict(domain="other.example"),
                       dict(ns=NS), dict(ns=["ns01.domaincontrol.com", "ns02.domaincontrol.com.other"])):
            with self.assertRaises(ValueError):
                gd.validate_new(DOMAIN, dict(NEW, **change), KEY, "")
        self.https.assert_not_called()

    def test_pat_checks_complete_unfiltered_zone_and_permits_only_parked_defaults(self):
        for value in ("Parked", "3.33.130.190", "15.197.148.33"):
            rows = [dict(DEFAULT_RECORDS[0], data=value), *DEFAULT_RECORDS[1:]]
            self.responses(reply(page(rows)))
            self.assertIs(gd.validate_new(DOMAIN, NEW, KEY, ""), False)
            self.request("GET", f"/v3/domains/zones/{DOMAIN}/dns-records?page=1&pageSize=100&totalRequired=true")

    def test_preserve_only_the_single_default_godaddy_dmarc(self):
        default = "v=DMARC1; p=quarantine; adkim=r; aspf=r; rua=mailto:dmarc_rua@onsecureserver.net;"
        self.assertEqual(gd.DEFAULT_DMARC, default)
        row = dict(type="TXT", name="_dmarc", data=default)
        for value in (default, '"' + default + '"', default.replace("; ", ";")):
            self.responses(reply(page(DEFAULT_RECORDS + [dict(row, data=value)])))
            self.assertIs(gd.validate_new(DOMAIN, NEW, KEY, ""), True)
        for added in ([row, row], [dict(row, name="@")], [dict(row, data=default + " pct=50;")],
                      [dict(row, data=default.replace("quarantine", "none"))],
                      [dict(row, data=default.replace("onsecureserver.net", "other.example"))],
                      [row, dict(type="MX", name="@", data="mx.example")]):
            self.responses(reply(page(DEFAULT_RECORDS + added)))
            with self.subTest(added=added), self.assertRaises(ValueError):
                gd.validate_new(DOMAIN, NEW, KEY, "")

    def test_mail_custom_records_foreign_delegation_and_incomplete_zones_stop(self):
        for kind, name, value in [("A", "@", "8.8.8.8"), ("AAAA", "@", "::1"), ("A", "ftp", "3.33.130.190"),
                                  ("MX", "@", "mail.example"), ("TXT", "@", "v=spf1 -all"),
                                  ("TXT", "_dmarc", "v=DMARC1"), ("CAA", "@", "issue"),
                                  ("NS", "store", DEFAULT_NS[1]), ("NS", "@", "foreign.example"),
                                  ("CNAME", "www", "other.example."), ("CNAME", "_domainconnect", "other.example")]:
            self.responses(reply(page(DEFAULT_RECORDS + [dict(type=kind, name=name, data=value)])))
            with self.subTest(kind=kind, name=name), self.assertRaises(ValueError):
                gd.validate_new(DOMAIN, NEW, KEY, "")
        for data in [page([]), page([{}]), page(DEFAULT_RECORDS[:-1]), page(DEFAULT_RECORDS, totalPages=2),
                     page(DEFAULT_RECORDS, totalItems=100), page(DEFAULT_RECORDS, links=[dict(rel="next")]),
                     {"items": DEFAULT_RECORDS}]:
            self.responses(reply(data))
            with self.assertRaises(ValueError):
                gd.validate_new(DOMAIN, NEW, KEY, "")
            self.assertEqual(self.conn.request.call_args.args[0], "GET")

    def test_legacy_records_check_for_an_additional_page(self):
        self.responses(reply(DEFAULT_RECORDS), reply([]))
        self.assertIs(gd.validate_new(DOMAIN, NEW, KEY, SECRET), False)
        path = f"/v1/domains/{DOMAIN}/records"
        self.assertEqual([c.args for c in self.conn.request.call_args_list],
                         [("GET", path + "?offset=0&limit=100"), ("GET", path + "?offset=6&limit=1")])
        self.responses(reply(DEFAULT_RECORDS), reply([dict(type="MX", name="@", data="mail.example")]))
        with self.assertRaises(ValueError):
            gd.validate_new(DOMAIN, NEW, KEY, SECRET)

    def test_pat_only_replaces_nameservers_with_one_idempotent_request(self):
        for names in (NS, ADVANCED):
            self.responses(reply(OP, 202))
            self.assertEqual(gd.set_ns(DOMAIN, names, KEY, ""), OP["operationId"])
            req = self.request("PUT", f"/v3/domains/domain-names/{DOMAIN}/nameservers")
            self.assertEqual(json.loads(req["body"]), names)
            self.assertRegex(req["headers"]["Idempotency-Key"], r"^[a-f0-9-]{36}$")

    def test_classic_patch_sends_no_flags_or_unrelated_fields(self):
        for code in (200, 204):
            self.responses(reply(b"", code))
            self.assertEqual(gd.set_ns(DOMAIN, NS, KEY, SECRET), "")
            req = self.request("PATCH", "/v1/domains/" + DOMAIN, SECRET)
            self.assertEqual(json.loads(req["body"]), {"nameServers": NS})

    def test_operation_poll_never_resubmits_or_follows_provider_links(self):
        op_id = OP["operationId"]
        for status, fields in (("CONFIRMED", {}), ("EXECUTING", {}), ("COMPLETED", {"result": {}}),
                               ("FAILED", {"error": {"name": "DENIED", "message": SECRET, "correlationId": "1"}})):
            self.responses(reply(dict(OP, status=status, links=[{"href": "https://other.example"}], **fields)))
            self.assertEqual(gd.operation(DOMAIN, op_id, KEY, ""), status)
            self.assertIsNone(self.request("GET", "/v3/domains/operations/" + op_id)["body"])

    def test_operation_rejects_unknown_identity_and_contradictory_results(self):
        op_id = OP["operationId"]
        for value, secret in ((op_id, SECRET), ("../" + op_id, ""), (op_id + "?query", ""), (None, "")):
            with self.assertRaises(ValueError):
                gd.operation(DOMAIN, value, KEY, secret)
        self.https.assert_not_called()
        for change in (dict(operationId="98765432" + op_id[8:]), dict(domain="other.example"), dict(domain=None),
                       dict(type="REGISTER"), dict(status="UNKNOWN"), dict(status="EXECUTING", result={}),
                       dict(status="FAILED"), dict(status="FAILED", error={}), dict(status="COMPLETED"),
                       dict(status="COMPLETED", result={}, error={"message": SECRET})):
            self.responses(reply(dict(OP, **change)))
            with self.subTest(change=change), self.assertRaises(ValueError) as exc:
                gd.operation(DOMAIN, op_id, KEY, "")
            self.assertNotIn(SECRET, str(exc.exception))
            self.request("GET", "/v3/domains/operations/" + op_id)

    def test_explicit_rejection_is_distinct_from_network_uncertainty(self):
        for code in (400, 401, 403, 404, 409, 422, 429):
            self.responses(reply({"error": SECRET}, code))
            with self.subTest(code=code), self.assertRaises(gd.Rejected) as exc:
                gd.set_ns(DOMAIN, NS, KEY, SECRET)
            self.assertNotIn(SECRET, str(exc.exception))
            self.conn.request.assert_called_once()
        for response in [reply({}, 301), reply({}, 408), reply({}, 500), TimeoutError(KEY), OSError(SECRET),
                         reply(b"{" + SECRET.encode(), 202), reply({"error": SECRET}, 202),
                         reply(dict(OP, domain="wrong.example"), 202), reply(dict(OP, status="FAILED"), 202),
                         reply(dict(OP, type="REGISTER"), 202), reply(b"x" * (1024 * 1024 + 1), 202)]:
            self.responses(response)
            with self.assertRaises(ValueError) as exc:
                gd.set_ns(DOMAIN, NS, KEY, "")
            self.assertNotIsInstance(exc.exception, gd.Rejected)
            for secret in (KEY, SECRET):
                self.assertNotIn(secret, str(exc.exception))
            self.conn.request.assert_called_once()
            self.conn.close.assert_called_once()
