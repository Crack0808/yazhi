"""以保留的 example 名稱和 RFC 5155 附錄雜湊離線測試，絕不查詢實際網域。"""
import unittest
from unittest.mock import patch

from serpwatch import provision_delegation as dns


DOMAIN = "c.example"
SERVERS = ["one.example", "two.example"]
APEX = "0p9mhaveqvm6t7vbl5lop2u3t2rp3tom"
START = "35mthgpgcu1qg68fab165klnsnk3dpvl"
TARGET = "4g6p9u5gvfshp30pqecj98b3maqbn1ck"


def rr(kind, data, name=DOMAIN):
    return {"type": kind, "name": name + ".", "TTL": 300, "data": data}


def signature(kind, name):
    # Google JSON 使用小寫涵蓋類型和 Unix 時間戳。
    return rr(46, f"{kind.lower()} 13 {len(name.split('.'))} 300 1893456000 1577836800 23 example. AwQ=", name)


def response(kind=43, **kwargs):
    return {"Status": 0, "RD": True, "RA": True, "CD": False, "TC": False, "AD": True,
            "Question": [{"name": DOMAIN + ".", "type": kind}], **kwargs}


SOA = [rr(6, "ns.example. hostmaster.example. 1 60 60 600 60", "example"), signature("SOA", "example")]
NSEC = [rr(47, "d.example. NS NSEC RRSIG"), signature("NSEC", DOMAIN)]
OPT_OUT = [
    rr(50, f"1 1 12 aabbccdd {START} NS SOA RRSIG DNSKEY NSEC3PARAM", APEX + ".example"),
    signature("NSEC3", APEX + ".example"),
    rr(50, "1 1 12 aabbccdd 5AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA NS DS RRSIG", START + ".example"),
    signature("NSEC3", START + ".example"),
]
ANSWERS = [rr(2, "TWO.EXAMPLE."), rr(2, "One.Example")]


class DelegationTests(unittest.TestCase):
    def setUp(self):
        api = patch.object(dns, "request")
        self.addCleanup(api.stop)
        self.api = api.start()

    def denied(self, reply):
        self.api.return_value = (reply, {})
        with self.assertRaises(ValueError) as error:
            dns.no_ds(DOMAIN)
        self.assertNotIn("private-data", str(error.exception))
        self.assertNotIn(DOMAIN, str(error.exception))

    def test_signed_nsec_and_exact_request(self):
        self.api.return_value = response(Authority=SOA + NSEC, Comment="Response from 192.0.2.1."), {}
        self.assertIsNone(dns.no_ds("C.Example."))
        self.api.assert_called_once_with("GET", "https://dns.google/resolve", timeout=10, params={
            "name": DOMAIN, "type": "DS", "do": 1, "cd": 0, "edns_client_subnet": "0.0.0.0/0"})
        self.denied(response(AD=False, Authority=SOA + NSEC))
        self.denied(response(Authority=SOA + [rr(47, "d.example. NS DS RRSIG"), NSEC[1]]))

    def test_nsec3_exact_and_opt_out_coverage(self):
        self.assertEqual(dns._digest(DOMAIN, 12, bytes.fromhex("AABBCCDD")), TARGET.upper())
        exact = [rr(50, f"1 0 12 AABBCCDD {APEX} NS", TARGET + ".example"),
                 signature("NSEC3", TARGET + ".example")]
        self.api.return_value = response(Authority=SOA + exact), {}
        self.assertIsNone(dns.no_ds(DOMAIN))
        self.api.return_value = response(AD=False, Authority=SOA + OPT_OUT, Comment="Response from 2001:db8::1."), {}
        self.assertIsNone(dns.no_ds(DOMAIN))
        for data in (f"1 0 12 aabbccdd {APEX}", f"1 1 12 - {APEX}", f"1 1 12 aabbccdd {TARGET}",
                     f"1 1 12 aabbccdd 4{'0'*31}", f"1 1 999 aabbccdd {APEX}", "private-data"):
            self.denied(response(AD=False, Authority=SOA + OPT_OUT[:2] + [dict(OPT_OUT[2], data=data), OPT_OUT[3]]))
        for missing in range(4):
            self.denied(response(AD=False, Authority=SOA + OPT_OUT[:missing] + OPT_OUT[missing+1:]))

    def test_ds_or_unknown_answer_never_allows_a_switch(self):
        ds = rr(43, "42 13 2 private-data")
        self.api.return_value = response(Answer=[ds]), {}
        with self.assertRaisesRegex(ValueError, "仍有 DNSSEC DS"):
            dns.no_ds(DOMAIN)
        for patch_data in ({"Answer": [rr(5, "other.example.")]}, {"Answer": [rr(2, "other.example.")]},
                           {"Additional": [ds]}, {"Answer": None}, {"Authority": []}, {"Authority": SOA},
                           {"Authority": SOA + NSEC[:1]}, {"Authority": [dict(SOA[0], name="ample.")] + NSEC},
                           {"Question": [{"name": "example.", "type": 43}]}):
            self.denied({**response(Authority=SOA + NSEC), **patch_data})

    def test_delegated_requires_the_entire_unaliased_rrset(self):
        self.api.return_value = response(2, AD=False, Answer=ANSWERS), {}
        self.assertTrue(dns.delegated("C.EXAMPLE.", SERVERS))
        self.assertEqual(self.api.call_args.kwargs["params"]["type"], "NS")
        for records in ([], ANSWERS[:1], ANSWERS + [rr(2, "extra.example.")],
                        ANSWERS + [rr(5, "other.example.")], ANSWERS + [rr(39, "other.example.")],
                        [ANSWERS[0], dict(ANSWERS[1], name="other.example.")],
                        [ANSWERS[0], rr(2, "one.example..")], [None], {}):
            self.api.return_value = response(2, Answer=records), {}
            self.assertFalse(dns.delegated(DOMAIN, SERVERS))
        self.api.reset_mock()
        for servers in ([], ["one.example", "ONE.EXAMPLE."], [None], "one.example"):
            self.assertFalse(dns.delegated(DOMAIN, servers))
        with self.assertRaises(ValueError):
            dns.no_ds("https://private-data.example/")
        self.api.assert_not_called()

    def test_failures_are_closed_and_sanitized(self):
        for fields in ({"Status": 2}, {"Status": 3}, {"Status": False}, {"TC": True}, {"CD": True},
                       {"AD": "true"}, {"Question": []}, {"Question": [None]}, {"EDE": 6},
                       {"Comment": "DNSSEC validation failure. private-data"}):
            self.denied({**response(Authority=SOA + NSEC), **fields})
            self.api.return_value = {**response(2, Answer=ANSWERS), **fields}, {}
            self.assertFalse(dns.delegated(DOMAIN, SERVERS))
        for error in (dns.APIError(503, {"message": "private-data"}), OSError("private-data")):
            self.api.side_effect = error
            self.denied(None)
            self.assertFalse(dns.delegated(DOMAIN, SERVERS))
