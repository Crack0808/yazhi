"""在本機暫存資料庫核對平台覆蓋，不登入或送出發布請求。"""
from unittest.mock import patch

from serpwatch.plan import Planner
from serpwatch.publish_settings import get_channel, save_channel
from test_core import Base, DAY1


class AccountCoverageTests(Base):
    def setUp(self):
        super().setUp()
        self.planner = Planner(self.store, self.cfg)

    def account(self, alias, *, client="t", state="connected", identity="editor", rev=None):
        browser = rev is None
        with self.store.conn:
            self.store.conn.execute(
                "INSERT INTO media_accounts (client_id, platform, alias, mode, profile, salon, external_id, "
                "state, identity, channel_rev) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (client, "vocus" if browser else "104", alias, "browser" if browser else "webhook", alias,
                 alias if browser else "", "" if browser else alias, state, identity, rev or ""),
            )

    def coverage(self):
        return {row["id"]: row["state"] for row in self.planner.analyze(self.client)["coverage"]}

    def channel(self, **fields):
        save_channel(self.cfg, "t", {"rev": get_channel(self.cfg, "t")["rev"], **fields})
        return get_channel(self.cfg, "t")["rev"]

    def test_only_verified_accounts_of_current_client_count(self):
        self.account("other", client="other")
        self.account("empty", identity="")
        for state in ("disabled", "unbound", "waiting", "failed"):
            self.account(state, state=state)
        with patch("serpwatch.plan.get_channel") as settings:
            self.assertEqual(self.coverage()["vocus"], "missing")
            self.account("connected")
            coverage = self.coverage()
            self.assertEqual(coverage["vocus"], "account")
            self.assertEqual(coverage["facebook"], "account")
            settings.assert_not_called()

    def test_webhook_must_match_current_channel(self):
        self.account("old", rev=self.channel(endpoint="https://publish.example/hook", token="first"))
        self.assertEqual(self.coverage()["104"], "account")
        current = self.channel(token="second")
        self.assertEqual(self.coverage()["104"], "missing")
        self.account("current", rev=current)
        self.assertEqual(self.coverage()["104"], "account")
        self.channel(action="disconnect")
        self.assertEqual(self.coverage()["104"], "missing")

    def test_invalid_channel_does_not_block_other_platforms(self):
        self.account("local")
        self.account("remote", rev="old")
        (self.tmp / "publish-settings.json").write_text("{", encoding="utf-8")
        coverage = self.coverage()
        self.assertEqual(coverage["104"], "missing")
        self.assertEqual(coverage["vocus"], "account")
        self.assertEqual(coverage["facebook"], "account")

    def test_account_does_not_mark_other_authors_as_owned(self):
        article = "https://vocus.cc/article/other"
        self.save(self.serp({4: (article, "文章")}), DAY1)
        self.assertEqual(self.coverage()["vocus"], "others")
        self.account("editor")
        self.assertEqual(self.coverage()["vocus"], "account")
        self.client["labels"][article] = "owned"
        self.assertEqual(self.coverage()["vocus"], "ranked")
