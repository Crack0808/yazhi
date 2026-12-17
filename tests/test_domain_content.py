"""以暫存工作台驗證文章和站點流程。WordPress 與 Google 介面皆為模擬。"""
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from serpwatch.domain_watch import DAY
from serpwatch.web import App
from test_core import Base, KW


SITE = "https://blog.example/notes"
USER = "site-editor"
PASSWORD = "mock-wp-password"
RECEIPT = {"post_id": 42, "url": SITE + "/gardening/"}
PROP = "sc-domain:blog.example"
TOKEN = "mock-google-service-account-key"
GOOGLE = {"prop": PROP, "client_email": "test@demo.iam.gserviceaccount.com", "private_key": TOKEN}
ARTICLE = dict(nonce="a" * 32, kind="long", title="陽台菜園", body="整地\n\n播種", keyword=KW)


def site_fields(site):
    return dict(site_id=str(site["id"]), version=str(site["version"]))


def target(site):
    return dict(site_id=str(site["id"]), site_version=str(site["version"]))


def revision(article):
    return dict(article=str(article["id"]), version=str(article["version"]))


class ContentTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg.clients.append(dict(self.client, id="second", name="第二位客戶"))
        self.cfg.save()
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        self.content = self.app.content
        self.verify_wp = self.stub("domain_wp.verify_site", "編輯部")
        self.publish = self.stub("domain_wp.publish_post", RECEIPT)
        self.read = self.stub("domain_wp.read_post", RECEIPT)
        self.verify_gsc = self.stub("domain_gsc.verify", GOOGLE)
        self.submit = self.stub("domain_gsc.submit", None)
        self.inspect = self.stub("domain_gsc.inspect", {"status": "indexed", "detail": "已建立索引"})

    def stub(self, method, result):
        mock = patch("serpwatch.domain_content." + method, return_value=result, autospec=True)
        self.addCleanup(mock.stop)
        return mock.start()

    def post(self, action, **fields):
        form = dict(csrf=self.app.publisher.csrf, client="t", action=action)
        location = self.content.post({**form, **fields})
        self.assertNotIn(PASSWORD, location)
        self.assertNotIn(TOKEN, location)
        return location

    def connect(self, url=SITE, client="t"):
        self.post("connect", site=url + "/", username=USER, password=PASSWORD, client=client)
        return next(s for s in self.content.sites(client) if s["site"] == url)

    def link(self, site):
        client = site["client_id"]
        self.post("link_gsc", **site_fields(site), client=client, prop=PROP, grant=json.dumps(GOOGLE))
        return self.content.site(client, site["id"])

    def write(self, action, site=None, old=None, **edits):
        form = {**ARTICLE, **edits}
        if site:
            form.update(target(site))
        if old:
            form.update(revision(old))
        location = self.post(action, **form)
        aid = parse_qs(urlsplit(location).query)["article"][0]
        return self.content.article(form.get("client", "t"), aid)

    def test_connect_disconnect_preserves_history_but_removes_local_credentials(self):
        site = self.connect()
        self.verify_wp.assert_called_once_with(SITE, USER, PASSWORD)
        self.assertEqual(site["identity"], "編輯部")
        private = self.app.direct.root / ("wp-" + site["profile"] + ".json")
        self.assertEqual(private.stat().st_mode & 0o077, 0)
        self.assertEqual(self.app.direct.root.stat().st_mode & 0o077, 0)
        self.assertEqual(json.loads(private.read_text())["password"], PASSWORD)
        with self.assertRaises(ValueError):
            self.connect()
        self.assertEqual(self.verify_wp.call_count, 1)
        item = self.write("save", site)
        linked = self.link(site)
        self.assertIn(TOKEN, private.read_text())
        dump = "\n".join(self.app.store.conn.iterdump()) + self.cfg_path.read_text()
        for secret in (TOKEN, PASSWORD):
            self.assertNotIn(secret, dump)
        self.post("disconnect", **site_fields(linked))
        self.assertFalse(private.exists())
        self.assertFalse(self.content.site("t", site["id"])["connected"])
        self.assertEqual(self.content.article("t", item["id"]), item)
        new = self.connect()
        self.assertEqual(site["id"], new["id"])
        self.assertNotEqual(site["profile"], new["profile"])
        self.assertEqual(new["prop"], "")
        with self.assertRaises(ValueError):
            self.write("publish", site, item)
        self.publish.assert_not_called()

    def test_csrf_or_verification_failure_never_stores_a_grant(self):
        with self.assertRaises(ValueError):
            self.post("connect", site=SITE, username=USER, password=PASSWORD, csrf="invalid")
        self.verify_wp.assert_not_called()
        self.verify_wp.side_effect = ValueError("無發文權限")
        with self.assertRaises(ValueError):
            self.connect()
        self.assertFalse(self.content.sites("t"))
        self.assertFalse(list(self.app.direct.root.glob("wp-*.json")))

    def test_disconnect_and_reconnect_after_missing_or_damaged_grant(self):
        for damaged in (False, True):
            with self.subTest(damaged=damaged):
                site = self.connect()
                private = self.app.direct.root / ("wp-" + site["profile"] + ".json")
                if damaged:
                    private.write_text("invalid json")
                else:
                    private.unlink()
                self.post("disconnect", **site_fields(site))
                self.assertFalse(private.exists())
                self.assertFalse(self.content.site("t", site["id"])["connected"])
        self.assertTrue(self.connect()["connected"])

    def test_offline_drafts_require_valid_content_and_current_revision(self):
        draft = self.write("save", kind="short", keyword="")
        self.assertEqual((draft["state"], draft["kind"], draft["site_id"]), ("draft", "short", None))
        edited = self.write("save", old=draft, title="新標題")
        self.assertEqual(edited["id"], draft["id"])
        for old, fields in [(draft, {}), (edited, {"nonce": "b" * 32}), (edited, {"body": " "}),
                            (edited, {"kind": "video"}), (edited, {"keyword": "未監控的詞"})]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.write("save", old=old, **fields)
        self.assertEqual(self.content.article("t", draft["id"])["title"], "新標題")
        self.verify_wp.assert_not_called()
        self.publish.assert_not_called()

    def test_publish_requires_site_and_active_keyword_then_updates_same_post(self):
        site = self.connect()
        for selected, keyword in [(None, KW), (site, ""), (site, "未監控")]:
            with self.assertRaises(ValueError):
                self.write("publish", selected, keyword=keyword)
        self.publish.assert_not_called()
        draft = self.write("save")
        first = self.write("publish", site, draft)
        self.publish.assert_called_once_with(SITE, USER, PASSWORD, ARTICLE["title"], ARTICLE["body"], 0)
        self.assertEqual((first["state"], first["url"], first["post_id"]), ("published", RECEIPT["url"], 42))
        self.assertTrue(first["published_at"])
        with self.assertRaises(ValueError):
            self.write("publish", self.connect("https://other.example"), first)
        changed = self.write("save", site, first, body="修訂版")
        self.assertEqual(changed["post_id"], 42)
        updated = self.write("publish", site, changed, body="修訂版")
        self.publish.assert_called_with(SITE, USER, PASSWORD, ARTICLE["title"], "修訂版", 42)
        self.assertEqual(self.publish.call_count, 2)
        self.assertEqual((updated["id"], updated["post_id"]), (first["id"], 42))
        self.assertEqual(len(self.content.articles("t")), 1)

    def test_repeated_submission_and_pending_operations_never_send_a_second_post(self):
        site = self.connect()

        def during_publish(*args):
            row = self.content.articles("t")[0]
            self.assertEqual(row["state"], "pending")
            with self.assertRaises(ValueError):
                self.write("publish", site, row)
            with self.assertRaises(ValueError):
                self.post("disconnect", **site_fields(site))
            with self.assertRaises(ValueError):
                self.post("reset", **revision(row), confirmed="1")
            return RECEIPT

        self.publish.side_effect = during_publish
        published = self.write("publish", site)
        self.assertEqual(published["state"], "published")
        with self.assertRaises(ValueError):
            self.write("publish", site)
        self.assertEqual(self.publish.call_count, 1)
        self.assertEqual(len(self.content.articles("t")), 1)

    def test_timeout_requires_read_only_reconciliation_or_confirmed_reset(self):
        site = self.connect()
        self.publish.side_effect = TimeoutError(PASSWORD)
        uncertain = self.write("publish", site)
        self.assertEqual(uncertain["state"], "unknown")
        self.assertNotIn(PASSWORD, uncertain["error"])
        with self.assertRaises(ValueError):
            self.write("publish", site, uncertain)
        with self.assertRaises(ValueError):
            self.post("reset", **revision(uncertain))
        self.post("recover", **revision(uncertain), post_id="42")
        self.read.assert_called_once_with(SITE, USER, PASSWORD, 42, expected=(uncertain["title"], uncertain["body"]))
        self.assertEqual(self.content.article("t", uncertain["id"])["state"], "published")
        self.assertEqual(self.publish.call_count, 1)
        other = self.write("publish", site, nonce="b" * 32)
        with self.assertRaises(ValueError):
            self.post("recover", **revision(other), post_id="42")
        self.post("reset", **revision(other), confirmed="1")
        self.assertEqual(self.content.article("t", other["id"])["state"], "draft")
        self.assertEqual(self.publish.call_count, 2)

    def test_other_client_cannot_publish_disconnect_or_touch_an_article_by_id(self):
        site = self.connect()
        draft = self.write("save", site)
        for action, fields in [
            ("publish", {**ARTICLE, **target(site)}), ("save", {**ARTICLE, **revision(draft)}),
            ("disconnect", site_fields(site)), ("link_gsc", site_fields(site)),
            ("inspect", revision(draft)), ("recover", dict(revision(draft), post_id="42")),
        ]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.post(action, client="second", **fields)
        self.assertEqual(self.content.sites("second"), [])
        self.assertEqual(self.content.articles("second"), [])
        self.assertEqual(self.content.article("t", draft["id"]), draft)
        self.assertEqual(self.content.site("t", site["id"]), site)
        for api in (self.publish, self.verify_gsc, self.inspect, self.read):
            api.assert_not_called()

    def test_search_console_sitemap_and_unlink_keep_wordpress_independent(self):
        site = self.link(self.connect())
        self.verify_gsc.assert_called_once_with(SITE, PROP, json.dumps(GOOGLE))
        for url in [SITE + "-other/map.xml", "https://different.example/map.xml", SITE + "/../map.xml"]:
            with self.assertRaises(ValueError):
                self.post("sitemap", **site_fields(site), sitemap=url)
        self.submit.assert_not_called()
        sitemap = SITE + "/wp-sitemap.xml"
        self.post("sitemap", **site_fields(site), sitemap=sitemap)
        self.submit.assert_called_once_with(GOOGLE, sitemap)
        submitted = self.content.site("t", site["id"])
        self.assertEqual(submitted["sitemap"], sitemap)
        self.assertTrue(submitted["submitted"])
        self.post("unlink_gsc", **site_fields(submitted))
        current = self.content.site("t", site["id"])
        self.assertEqual((current["sitemap"], current["submitted"], current["prop"]), ("", "", ""))
        self.assertNotIn(TOKEN, (self.app.direct.root / ("wp-" + current["profile"] + ".json")).read_text())
        item = self.write("publish", current)
        with self.assertRaises(ValueError):
            self.post("inspect", **revision(item))
        self.inspect.assert_not_called()

    def test_wrong_client_or_site_in_private_file_prevents_publishing(self):
        site = self.connect()
        key = "wp-" + site["profile"]
        grant = self.app.direct._read(key)
        for change in ({"client": "second"}, {"site": "https://other.example"}):
            self.app.direct._save(key, {**grant, **change})
            with self.assertRaises(ValueError):
                self.write("publish", site)
        self.publish.assert_not_called()
        self.assertFalse(self.content.articles("t"))

    def test_daily_inspection_only_checks_published_posts_and_update_invalidates_old_data(self):
        site = self.link(self.connect())
        self.write("save", site, nonce="b" * 32)
        item = self.write("publish", site)
        with patch("serpwatch.domain_content.time") as clock:
            clock.time.return_value = 1800000000
            self.content.tick()
            self.content.tick()
            self.inspect.assert_called_once_with(GOOGLE, RECEIPT["url"])
            checked = self.content.article("t", item["id"])
            self.assertEqual((checked["inspection"], checked["coverage"]), ("indexed", "已建立索引"))
            self.assertEqual(checked["next_check"], clock.time() + DAY)
            clock.time.return_value += DAY
            self.content.tick()
            self.assertEqual(self.inspect.call_count, 2)
        updated = self.write("publish", site, checked, body="已更新")
        self.assertEqual((updated["inspection"], updated["coverage"], updated["next_check"]), ("", "", 0))

    def test_google_timeout_does_not_change_publication_and_does_not_leak_credentials(self):
        site = self.link(self.connect())
        article = self.write("publish", site)
        self.inspect.side_effect = OSError(TOKEN)
        self.post("inspect", **revision(article))
        item = self.content.article("t", article["id"])
        self.assertEqual((item["state"], item["inspection"]), ("published", "error"))
        self.assertNotIn(TOKEN, item["coverage"])
        self.inspect.side_effect = None
        self.post("inspect", **revision(article))
        self.assertEqual(self.content.article("t", article["id"])["inspection"], "indexed")

    def test_old_inspection_cannot_replace_new_revision_or_run_twice_in_parallel(self):
        site = self.link(self.connect())
        article = self.write("publish", site)

        def delayed_result(grant, url):
            with self.assertRaises(ValueError):
                self.post("inspect", **revision(article))
            self.write("publish", site, article, title="改版標題")
            return {"status": "excluded", "detail": "舊版結果"}

        self.inspect.side_effect = delayed_result
        self.post("inspect", **revision(article))
        self.assertEqual(self.inspect.call_count, 1)
        new = self.content.article("t", article["id"])
        self.assertEqual((new["title"], new["inspection"], new["coverage"]), ("改版標題", "", ""))

    def create_inspection_queue(self):
        # 前十筆來自同一客戶，下一筆屬於另一個有有效授權的客戶。
        old = self.link(self.connect())
        for i in range(1, 11):
            self.publish.return_value = {"post_id": i, "url": SITE + f"/post-{i}/"}
            self.write("publish", old, nonce=f"{i:032x}")
        new = self.link(self.connect("https://blog.example/second", client="second"))
        self.publish.return_value = {"post_id": 11, "url": new["site"] + "/recent/"}
        current = self.write("publish", new, client="second")
        return old, current

    def test_invalid_grants_do_not_permanently_block_next_batch(self):
        old, current = self.create_inspection_queue()
        (self.app.direct.root / ("wp-" + old["profile"] + ".json")).unlink()
        self.content.tick()
        self.content.tick()
        self.inspect.assert_called_once_with(GOOGLE, current["url"])
        self.assertEqual(self.content.article("second", current["id"])["inspection"], "indexed")

    def test_removed_client_does_not_consume_daily_check_queue(self):
        _, current = self.create_inspection_queue()
        self.cfg.clients[:] = [c for c in self.cfg.clients if c["id"] == "second"]
        self.cfg.save()
        self.content.tick()
        self.content.tick()
        self.inspect.assert_called_once_with(GOOGLE, current["url"])
