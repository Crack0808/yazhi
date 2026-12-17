"""自動建站後的綁定測試。僅使用暫存工作台及模擬的 WordPress 權限查詢。"""
import json
from unittest.mock import patch

from serpwatch.web import App
from test_core import Base


SITE = "https://news.example/journal"
ALIAS = "https://NEWS.example:443/journal/"
USER = "created-editor"
PASSWORD = "mock-application-password"


class AutoBindingTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg.clients.append(dict(self.client, id="second", name="另一客戶"))
        self.cfg.save()
        self.app = self.open_app()
        self.content = self.app.content
        verify = patch("serpwatch.domain_content.domain_wp.verify_site", autospec=True, return_value="編輯")
        self.addCleanup(verify.stop)
        self.verify = verify.start()

    def open_app(self):
        app = App(self.cfg)
        self.addCleanup(app.store.conn.close)
        return app

    def grant_file(self, site):
        return self.app.direct.root / ("wp-" + site["profile"] + ".json")

    def test_binds_verified_canonical_site_and_returns_only_local_id(self):
        sid = self.content.bind_provisioned("t", ALIAS, " " + USER, PASSWORD + " ")
        self.assertIs(type(sid), int)
        self.verify.assert_called_once_with(SITE, USER, PASSWORD)
        site = self.content.site("t", sid)
        self.assertEqual((site["site"], site["identity"], site["connected"]), (SITE, "編輯", 1))
        path = self.grant_file(site)
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertEqual(json.loads(path.read_text()),
                         dict(client="t", site=SITE, username=USER, password=PASSWORD))
        self.assertNotIn(PASSWORD, "\n".join(self.app.store.conn.iterdump()))
        self.assertNotIn(PASSWORD, self.cfg_path.read_text())

    def test_retry_preserves_manual_binding_and_does_not_access_existing_grant(self):
        form = dict(site=SITE, username=USER, password=PASSWORD)
        self.assertTrue(self.content.connect("t", form).startswith("/domains?"))
        site = self.content.sites("t")[0]
        before = self.grant_file(site).read_bytes()
        with patch.object(self.app.direct, "_read") as read, patch.object(self.app.direct, "_save") as save:
            self.assertEqual(self.content.bind_provisioned("t", ALIAS, "other", "different"), site["id"])
            self.assertEqual(self.content.bind_provisioned("t", SITE, "", ""), site["id"])
            read.assert_not_called()
            save.assert_not_called()
        with self.assertRaises(ValueError):
            self.content.connect("t", form)
        self.assertEqual(self.content.sites("t"), [site])
        self.assertEqual(self.grant_file(site).read_bytes(), before)
        self.verify.assert_called_once()

    def test_foreign_binding_is_rejected_before_sending_credentials(self):
        sid = self.content.bind_provisioned("t", SITE, USER, PASSWORD)
        site = self.content.site("t", sid)
        with self.assertRaisesRegex(ValueError, "其他客戶") as exc:
            self.content.bind_provisioned("second", ALIAS, "another", "new-secret")
        for secret in (PASSWORD, "new-secret"):
            self.assertNotIn(secret, str(exc.exception))
        self.verify.assert_called_once()
        self.assertFalse(self.content.sites("second"))
        self.assertEqual(self.content.site("t", sid), site)

    def test_reconnect_uses_fresh_grant_and_keeps_same_site_id(self):
        sid = self.content.bind_provisioned("t", SITE, USER, PASSWORD)
        site = self.content.site("t", sid)
        self.content.configure("t", dict(site_id=sid, version=site["version"]), "disconnect")
        self.assertEqual(self.content.bind_provisioned("t", ALIAS, "another", "fresh-secret"), sid)
        new = self.content.site("t", sid)
        self.assertNotEqual(new["profile"], site["profile"])
        self.assertFalse(self.grant_file(site).exists())
        self.assertEqual(json.loads(self.grant_file(new).read_text())["password"], "fresh-secret")
        self.verify.assert_called_with(SITE, "another", "fresh-secret")

    def test_invalid_client_site_or_permissions_do_not_persist_anything(self):
        for args in [("unknown", SITE, USER, PASSWORD), ("t", "http://news.example", USER, PASSWORD),
                     ("t", SITE, "", PASSWORD), ("t", SITE, USER, "")]:
            with self.assertRaises(ValueError):
                self.content.bind_provisioned(*args)
        self.verify.assert_not_called()
        self.verify.side_effect = ValueError("無發布權限")
        with self.assertRaises(ValueError):
            self.content.bind_provisioned("t", SITE, USER, PASSWORD)
        self.assertFalse(self.content.sites("t"))
        self.assertFalse(list(self.app.direct.root.glob("wp-*.json")))

    def test_grant_write_failure_rolls_back_site_insert(self):
        with patch.object(self.app.direct, "_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.content.bind_provisioned("t", SITE, USER, PASSWORD)
        self.assertFalse(self.content.sites("t"))

    def test_client_removed_during_verification_never_gets_bound(self):
        def remove_client(*args):
            self.cfg.clients[:] = [c for c in self.cfg.clients if c["id"] != "t"]
            self.cfg.save()
            return "編輯"

        self.verify.side_effect = remove_client
        with self.assertRaises(ValueError):
            self.content.bind_provisioned("t", SITE, USER, PASSWORD)
        self.assertFalse(self.content.sites("t"))
        self.assertFalse(list(self.app.direct.root.glob("wp-*.json")))

    def bind_during_verification(self, client):
        other = self.open_app()

        def interleaved(url, username, password):
            if username == USER:
                other.content.bind_provisioned(client, SITE, "winner", "first-secret")
                return "較晚完成"
            return "最先完成"

        self.verify.side_effect = interleaved

    def test_same_client_race_returns_first_id_without_replacing_credentials(self):
        self.bind_during_verification("t")
        sid = self.content.bind_provisioned("t", ALIAS, USER, PASSWORD)
        site = self.content.site("t", sid)
        self.assertEqual(site["identity"], "最先完成")
        self.assertEqual(json.loads(self.grant_file(site).read_text())["password"], "first-secret")
        self.assertEqual(len(list(self.app.direct.root.glob("wp-*.json"))), 1)

    def test_different_client_claiming_site_during_verification_prevents_bind(self):
        self.bind_during_verification("second")
        with self.assertRaisesRegex(ValueError, "其他客戶"):
            self.content.bind_provisioned("t", ALIAS, USER, PASSWORD)
        self.assertFalse(self.content.sites("t"))
        self.assertEqual(len(self.content.sites("second")), 1)
        self.assertEqual(len(list(self.app.direct.root.glob("wp-*.json"))), 1)
