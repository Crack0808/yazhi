"""透過本機 HTTP 測試找宿主。帳戶、搜尋、工具目錄與自有頁面均使用離線替身。"""
import threading
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from serpwatch import host_tavily, search_grant, sitewide_tags, tavily_grant
from serpwatch.direct_http import APIError
from serpwatch.host_actions import PATH
from serpwatch.host_search import directory
from serpwatch.web import App
from test_core import Base, signed_in_handler, KW
import test_domain_web


URL = "https://sites.google.com/view/brand"
KEY = "private-test-serpapi-value"
SECRET = "private-diagnostic-detail"


class WebHostsTests(Base):
    visit = test_domain_web.DomainHTTPTests.visit

    def setUp(self):
        super().setUp()
        self.cfg.clients.append(dict(self.client, id="other", name="另一個客戶", labels={}))
        self.cfg.save()
        self.stub("serpwatch.search_grant.load_env")
        self.stub("serpwatch.search_grant.os").environ = {}
        self.account = self.stub("serpwatch.search_grant.request")
        self.account.return_value = (dict(account_id="test-account", api_key=KEY), {})
        self.stub("serpwatch.tavily_grant.load_env")
        self.stub("serpwatch.tavily_grant.os").environ = {}
        self.usage = self.stub("serpwatch.tavily_grant.request")
        self.usage.return_value = (dict(key={"usage": 0}), {})
        self.tavily = self.stub("serpwatch.host_tavily.request")
        self.tavily.return_value = (dict(results=[
            dict(title="Publish your site", url="https://help.tilda.cc/published", score=0.9),
            dict(title="Another builder <script>alert(1)</script>", url="https://news.org/guide?code=private", score=0.5)
        ]), {})
        self.search = self.stub("serpwatch.host_search.SerpApiProvider.search")
        self.search.return_value = self.serp({4: (URL, "自有頁面")})
        self.discover = self.stub("serpwatch.host_directory.discover")
        self.discover.return_value = [dict(id="Q123", name="Builder Test", domain="builder.example")]
        self.probe = self.stub("serpwatch.host_health._probe")
        self.probe.return_value = "HTTP 404，目前找不到頁面，請核對網址。"
        self.app = App(self.cfg)
        self.addCleanup(self.app.store.conn.close)
        server = ThreadingHTTPServer(("127.0.0.1", 0), signed_in_handler(self.app))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.origin = "http://127.0.0.1:%d" % server.server_port

    def stub(self, path):
        p = patch(path)
        self.addCleanup(p.stop)
        return p.start()

    def post(self, action, code=200, origin=None, **values):
        form = dict(client="t", csrf=self.app.publisher.csrf, action=action)
        page = self.visit(PATH, form={**form, **values}, code=code, origin=origin)
        for private in (KEY, SECRET):
            self.assertNotIn(private, page)
        return page

    def test_get_shows_real_controls_without_submitting_requests(self):
        self.assertIn(PATH, self.visit("/plan?client=t"))
        page = self.visit(PATH + "?client=t")
        for text in ("找宿主", "SerpAPI", "Google 協作平台", "WordPress.com", self.app.publisher.csrf):
            self.assertIn(text, page)
        self.visit(PATH + "?client=t&tab=directory")
        self.visit(PATH + "?client=t&tab=tracked")
        self.visit(PATH + "?client=missing", code=404)
        self.visit(PATH + "?client=t&days=99", code=400)
        self.visit(PATH + "?client=t&keyword=inactive", code=400)
        for backend in (self.account, self.search, self.discover, self.probe):
            backend.assert_not_called()

    def test_post_rejects_cross_origin_csrf_and_invalid_scope(self):
        self.post("save_key", 403, origin="https://other.example", api_key=KEY)
        self.post("save_key", 400, csrf="old", api_key=KEY)
        self.post("discover", 400, client="missing")
        self.post("discover", 400, tab="not-a-tab")
        self.post("refresh", 400, keyword="inactive")
        self.post("refresh", 400, keyword="")
        self.post("track", 400, url=URL, owned="1", track_keyword=KW, csrf="")
        self.post("remove_key", 400, csrf="expired")
        self.assertFalse(self.app.planner.tasks("t"))
        self.assertFalse(search_grant.stored(self.cfg))
        for backend in (self.account, self.search, self.discover, self.probe):
            backend.assert_not_called()

    def test_save_remove_and_wrong_provider_never_echo_secrets(self):
        wrong = "tvly-" + KEY
        self.assertIn("這是 Tavily 金鑰", self.post("save_key", 400, api_key=wrong))
        self.account.assert_not_called()
        self.account.side_effect = APIError(403, {"error": SECRET + KEY})
        self.assertIn("SerpAPI", self.post("save_key", 400, api_key=KEY))
        self.assertFalse(search_grant.stored(self.cfg))
        self.account.side_effect = None
        self.post("save_key", api_key=KEY)
        self.assertTrue(search_grant.stored(self.cfg))
        self.assertEqual(search_grant.key(self.cfg), KEY)
        self.assertNotIn(KEY, "\n".join(self.app.store.conn.iterdump()))
        self.assertNotIn(KEY, self.visit(PATH + "?client=other"))
        self.post("remove_key")
        self.assertFalse(search_grant.stored(self.cfg))
        self.assertIn("SerpAPI", self.post("refresh", 400, keyword=KW))
        self.search.assert_not_called()

    def test_rank_search_is_scoped_and_reuses_recent_snapshot(self):
        self.post("save_key", api_key=KEY)
        self.search.side_effect = RuntimeError(SECRET + KEY)
        error = self.post("refresh", 400, keyword=KW)
        self.assertIn("SerpAPI", error)
        self.assertFalse(self.app.store.runs("t", KW, 10))
        self.search.side_effect = None
        self.search.reset_mock()
        self.post("refresh", keyword=KW, days="3")
        self.assertIn("5 分鐘", self.post("refresh", keyword=KW))
        self.search.assert_called_once_with(KW)
        runs = self.app.store.runs("t", KW, 10)
        self.assertEqual([row["provider"] for row in runs], ["serpapi"])
        self.assertEqual(self.app.store.results(runs[0]["id"])[3]["url"], URL)
        self.assertFalse(self.app.store.runs("other", KW, 10))
        self.assertFalse(self.app.planner.tasks("t"))
        self.probe.assert_not_called()

    def test_public_directory_does_not_need_serpapi_or_send_customer_data(self):
        self.assertIn("Builder Test", self.post("discover", keyword=KW))
        self.discover.assert_called_once_with()
        self.account.assert_not_called()
        self.search.assert_not_called()
        self.discover.side_effect = ValueError("目錄暫時無法取得")
        self.assertIn("目錄暫時無法取得", self.post("discover", 400, tab="directory"))
        self.assertEqual([t["id"] for t in directory(self.app.store)["tools"]], ["Q123"])

    def test_tavily_alone_finds_platforms_and_caches_public_topics_without_google(self):
        self.assertIn("tab=tavily", self.visit("/plan?client=t"))
        page = self.visit(PATH + "?client=t&tab=tavily")
        self.assertIn("Tavily 連線", page)
        self.assertNotIn("SerpAPI 連線", page)
        self.visit(PATH + "?client=t&tab=tavily&topic=bad", code=400)
        topic = dict(tab="tavily", topic="en", keyword=KW)
        self.post("tavily_search", 400, **topic)
        self.post("save_tavily", 400, api_key=KEY, **topic)
        self.post("save_tavily", 400, csrf="", api_key="tvly-" + KEY, **topic)
        self.usage.assert_not_called()
        self.tavily.assert_not_called()
        self.post("save_tavily", api_key="tvly-" + KEY, **topic)
        self.usage.assert_called_once()
        self.tavily.assert_not_called()
        self.assertEqual(tavily_grant.key(self.cfg), "tvly-" + KEY)
        self.assertFalse(search_grant.stored(self.cfg))
        self.post("tavily_search", 400, tab="tavily", topic=KW)
        self.post("tavily_search", 403, origin="https://other.example", **topic)
        self.post("tavily_search", 400, csrf="", **topic)
        page = self.post("tavily_search", **topic)
        self.assertIn("搜尋找到的公開建頁平台 · 1", page)
        self.assertIn("待核實的搜尋來源 · 1", page)
        self.assertIn("news.org", page)
        self.assertNotIn("<script>alert(1)", page)
        self.assertNotIn("code=private", page)
        self.assertIn("5 分鐘", self.post("tavily_search", client="other", **topic))
        self.tavily.assert_called_once()
        self.assertNotIn(KW, str(self.tavily.call_args))
        self.assertNotIn(KEY, "\n".join(self.app.store.conn.iterdump()))
        self.assertEqual(self.app.store.runs("t", KW, 10), [])
        self.account.assert_not_called()
        self.search.assert_not_called()
        self.probe.assert_not_called()
        self.discover.assert_not_called()
        self.post("save_key", api_key=KEY)
        self.post("remove_tavily", **topic)
        self.assertFalse(tavily_grant.stored(self.cfg))
        self.assertTrue(search_grant.stored(self.cfg))

    def test_keyless_button_uses_only_free_search_and_shares_cached_results(self):
        opts = dict(tab="tavily", topic="zh")
        page = self.visit(PATH + "?client=t&tab=tavily&topic=zh")
        self.assertIn('name="action" value="tavily_keyless"', page)
        self.assertNotIn('name="action" value="tavily_search"', page)
        self.assertIn("免金鑰探索", page)
        self.assertIn('data-confirm="使用 Tavily 免金鑰模式', page)
        self.assertIn("有查詢次數限制", page)
        self.assertIn("驗證並儲存", page)
        self.post("tavily_keyless", 403, origin="https://other.example", **opts)
        self.post("tavily_keyless", 400, csrf="", **opts)
        self.post("tavily_keyless", 400, tab="tavily", topic=KW)
        self.tavily.assert_not_called()
        self.assertIn("news.org", self.post("tavily_keyless", **opts))
        self.assertEqual(self.tavily.call_args.kwargs["headers"]["X-Tavily-Access-Mode"], "keyless")
        self.assertNotIn("token", self.tavily.call_args.kwargs)
        self.usage.assert_not_called()
        self.assertFalse(tavily_grant.stored(self.cfg))
        page = self.post("save_tavily", api_key="tvly-" + KEY, **opts)
        self.assertIn('name="action" value="tavily_search"', page)
        self.assertIn("合計最多 2 點", page)
        self.assertIn("5 分鐘", self.post("tavily_search", client="other", **opts))
        self.tavily.assert_called_once()

    def test_keyless_request_never_upgrades_to_paid_and_shares_inflight_lock(self):
        opts = dict(tab="tavily", topic="en")
        self.post("save_tavily", api_key="tvly-" + KEY, **opts)

        def pending(*args, **kwargs):
            self.assertIn("正在處理相同的要求", self.post("tavily_search", 400, **opts))
            raise APIError(429, {"error": SECRET})

        self.tavily.side_effect = pending
        self.assertIn("免金鑰", self.post("tavily_keyless", 400, **opts))
        self.tavily.assert_called_once()
        self.assertNotIn("token", self.tavily.call_args.kwargs)
        self.tavily.side_effect = None
        self.assertIn("news.org", self.post("tavily_search", **opts))
        self.assertEqual(self.tavily.call_args.kwargs["token"], "tvly-" + KEY)
        self.assertIn("5 分鐘", self.post("tavily_keyless", client="other", **opts))
        self.assertEqual(self.tavily.call_count, 2)

    def test_sitewide_search_keeps_goodreads_separate_and_never_submits_user_keywords(self):
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": "2026-12-17", "ranks": {"instagram.com": dict(rank=4, subnets=1000),
                                               "photographers.org": dict(rank=520, subnets=740)}}
        address = PATH + "?client=t&tab=tavily&topic=sitewide"
        before = self.visit(address)
        self.assertIn("固定參考 · Goodreads", before)
        self.assertIn("引言來源規定", before)
        self.assertIn("能否提交取決於帳號權限", before)
        self.assertIn("全站公開標籤 · 0", before)
        self.assertIn("免金鑰搜尋全站標籤", before)
        self.tavily.assert_not_called()
        self.tavily.return_value = (dict(results=[
            dict(title="Add hashtags", url="https://help.instagram.com/351460621611097",
                 content="Add hashtags to your public posts and photos."),
            dict(title="Photo tags", url="https://help.photographers.org/articles/adding-photo-tags",
                 content="Add tags to your own photos. A public tag page displays photos from different authors."),
            dict(title="Tagging your blog", url="https://help.bloghub.org/guide/post-tags",
                 content="Add tags to your blog posts. A public tag page shows your own posts."),
            dict(title="Quotes tagged", url="https://www.goodreads.com/quotes/tag/example")]), {})
        opts = dict(tab="tavily", topic="sitewide", rounds="5", keyword=KW)
        page = self.post("tavily_keyless", **opts)
        for label in ("全站公開標籤 · 2", "固定參考 · Goodreads", "主查完成 5 / 5 輪",
                      'href="https://www.goodreads.com/quotes"', 'href="https://www.goodreads.com/community/guidelines"',
                      'href="/accounts?client=t&amp;new=1&amp;platform=instagram"', "新增並登入",
                      'href="https://www.instagram.com/"', "可開啟創作工具 · 1", "僅有官方說明 · 1"):
            self.assertIn(label, page)
        for excluded in ("bloghub.org", "/quotes/tag/", 'name="keyword"', 'id="author-keyword"', 'href=""'):
            self.assertNotIn(excluded, page)
        self.assertEqual(self.tavily.call_count, 5)
        queries = [c.kwargs["json_body"] for c in self.tavily.call_args_list]
        self.assertEqual(len({q["query"] for q in queries}), 5)
        for c in self.tavily.call_args_list:
            self.assertNotIn("token", c.kwargs)
            self.assertEqual(c.kwargs["headers"], {"X-Tavily-Access-Mode": "keyless"})
            self.assertEqual(c.kwargs["json_body"]["search_depth"], "basic")
            self.assertNotIn(KW, str(c.kwargs))
        scoped = self.visit(address + "&top=100")
        self.assertIn("全站公開標籤 · 1", scoped)
        self.assertIn("固定參考 · Goodreads", scoped)
        self.assertEqual(self.tavily.call_count, 5)
        self.assertNotIn("/quotes/tag/", "\n".join(self.app.store.conn.iterdump()))
        # 換一批搜尋後，舊入口仍能直接使用，調整門檻時也會套用到歷史結果。
        self.tavily.return_value = (dict(results=[
            dict(title="Tags for your blog", url="https://help.bloghub.org/guide/post-tags",
                 content="Add tags to your own posts. Only your own blog is included.")]), {})
        with patch("serpwatch.host_tavily.recent", return_value=False):
            refreshed = self.post("tavily_keyless", **opts)
        self.assertIn("本批符合門檻 0 個 · 先前找到 2 個", refreshed)
        self.assertIn("可開啟創作工具 · 1", refreshed)
        self.assertIn('href="https://www.instagram.com/"', refreshed)
        self.assertIn("固定參考 · Goodreads", refreshed)
        self.assertIn("本批符合門檻 0 個 · 先前找到 1 個", self.visit(address + "&top=100"))
        self.assertEqual(self.tavily.call_count, 10)
        self.assertEqual(len({c.kwargs["json_body"]["query"] for c in self.tavily.call_args_list}), 10)
        for backend in (self.probe, self.usage, self.search, self.discover):
            backend.assert_not_called()

    def test_sitewide_account_actions_are_scoped_to_this_client_and_verified_platforms(self):
        ranks = {"instagram.com": 4, "flickr.com": 69, "vocus.cc": 26361}
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": "2026-12-17", "ranks": {k: dict(rank=v, subnets=123) for k, v in ranks.items()}}
        db = self.app.store.conn
        with db:
            for domain in ranks:
                ref = sitewide_tags._WORKSPACES[domain]
                db.execute("""INSERT INTO sitewide_tags (domain,author_guide,archive_guide,verified,fetched_at,current)
                    VALUES (?,?,?,1,'2026-12-17',0)""", (domain, ref.guide, ref.archive))
            db.executemany("""INSERT INTO media_accounts
                (id,client_id,platform,alias,mode,salon,identity,profile,state) VALUES (?,?,?,?,?,?,?,?,?)""", [
                (1, "t", "vocus", "<編輯>", "browser", "自己的沙龍", "https://vocus.cc/user/writer", "p1", "connected"),
                (2, "t", "instagram", "圖片甲", "browser", "", "https://www.instagram.com/photo1", "p2", "connected"),
                (3, "t", "instagram", "圖片乙", "api", "", "author", "p3", "connected"),
                (4, "t", "instagram", "未驗證", "browser", "", "", "p4", "connected"),
                (5, "t", "instagram", "停用帳號", "browser", "", "https://www.instagram.com/photo5", "p5", "disabled"),
                (6, "other", "vocus", "客戶乙", "browser", "另一個沙龍", "https://vocus.cc/user/other", "p6", "connected"),
            ])
        address = PATH + "?client=t&tab=tavily&topic=sitewide"
        with patch.object(self.app.direct, "grant", return_value={}):
            page = self.visit(address)
        self.assertIn("固定參考 · Goodreads", page)
        self.assertIn("上傳相片", page)
        self.assertEqual(page.count('class="tag-channel"'), 2)
        self.assertIn("為自己的方格子文章加入關鍵字", page)
        self.assertIn("Instagram 圖片說明", page)
        self.assertIn("&lt;編輯&gt; · 自己的沙龍", page)
        self.assertIn("已連結 2 個可用帳號", page)
        self.assertIn("圖片甲", page)
        self.assertIn("圖片乙", page)
        for i in (1, 2, 3):
            self.assertIn(f'href="/accounts?client=t&amp;write={i}"', page)
        for absent in ("write=4", "write=5", "write=6", "客戶乙", "platform=flickr", "platform=goodreads", "<編輯>"):
            self.assertNotIn(absent, page)
        self.assertIn('href="/accounts?client=t&amp;new=1&amp;platform=vocus"', page)
        self.assertIn("撰寫文章", self.visit("/accounts?client=t&write=1"))
        other = self.visit(address.replace("client=t", "client=other"))
        self.assertIn("客戶乙", other)
        self.assertIn('href="/accounts?client=other&amp;write=6"', other)
        for absent in ("圖片甲", "圖片乙", "自己的沙龍", "write=1"):
            self.assertNotIn(absent, other)
        tid = self.app.planner.add(self.client, "new", "待確認稿件", KW, platform="vocus")
        with db:
            db.execute("""INSERT INTO task_publications(task_id,version,headline,content,state,updated_at,account_id)
                VALUES (?,1,'標題','內容','pending','2026-12-17',1)""", (tid,))
            # 同一網域的一般說明文件無法代表已核實的發文能力。
            db.execute("""UPDATE sitewide_tags SET verified=0,author_guide='https://help.instagram.com/guide/own',
                archive_guide='https://help.instagram.com/guide/collection',workspace='https://www.instagram.com/my/photos'
                WHERE domain='instagram.com'""")
        blocked = self.visit(address)
        self.assertIn("有文章等待確認", blocked)
        self.assertIn("管理帳號", blocked)
        self.assertIn("https://www.instagram.com/my/photos", blocked)
        self.assertNotIn("撰寫並帶標籤", blocked)
        self.assertNotIn("platform=instagram", blocked)
        self.tavily.assert_not_called()

    def test_own_work_tag_editors_are_scoped_to_client_and_not_tag_directories(self):
        with self.app.store.conn:
            self.app.store.conn.executemany("""INSERT INTO content_sites
                (client_id, site, identity, profile) VALUES (?, ?, 'private-identity', 'private-profile')""",
                [("t", "https://mine.org/blog"), ("other", "https://another.org")])
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": "2026-12-17", "ranks": {"wordpress.com": dict(rank=40, subnets=1010),
                                              "journal.org": dict(rank=150, subnets=600)}}
        self.tavily.return_value = (dict(results=[
            dict(title="Post tags", url="https://wordpress.com/support/posts/tags/"),
            dict(title="Your post tags", url="https://help.journal.org/guide/using-tags", raw_content=(
                "Create a new tag for your own blog post. A public tag page is automatically created "
                "for each tag on your blog and lists all your published posts. [Write a post](https://journal.org/posts/new)")),
            dict(title="Popular tags", url="https://books.org/tags/fiction")
        ]), {})
        opts = dict(tab="tavily", topic="authors", rounds="3", keyword=KW, api_key="tvly-" + KEY)
        page = self.post("tavily_once", **opts)
        for label in ('可新增標籤並產生站內標籤頁 · 2', 'href="https://journal.org/posts/new"',
                      'href="https://wordpress.com/post"', 'href="https://mine.org/blog/wp-admin/post-new.php"',
                      'href="https://mine.org/blog/wp-admin/edit-tags.php?taxonomy=post_tag"',
                      'data-copy="author-keyword"', "官方資料配對", "文件自動辨識"):
            self.assertIn(label, page)
        for excluded in ("another.org", "private-identity", "private-profile", "/tags/fiction", "含補查"):
            self.assertNotIn(excluded, page)
        self.assertEqual(self.tavily.call_count, 3)
        for call in self.tavily.call_args_list:
            self.assertEqual(call.kwargs["json_body"]["search_depth"], "basic")
            for private in (KW, "mine.org", "another.org"):
                self.assertNotIn(private, str(call.kwargs["json_body"]))
        other = self.visit(PATH + "?client=other&tab=tavily&topic=authors&top=100")
        self.assertIn("可新增標籤並產生站內標籤頁 · 1", other)
        self.assertIn("another.org/wp-admin", other)
        self.assertNotIn("mine.org", other)
        self.assertEqual(self.tavily.call_count, 3)
        self.assertNotIn(KEY, "\n".join(self.app.store.conn.iterdump()))
        self.assertFalse(tavily_grant.stored(self.cfg))
        self.probe.assert_not_called()
        self.search.assert_not_called()

    def test_public_catalog_has_clickable_indexes_and_an_independent_five_query_budget(self):
        key = "tvly-" + KEY
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": "2026-01-01T00:00:00",
            "ranks": {"books.org": {"rank": 95, "subnets": 60}, "art.org": {"rank": 130, "subnets": 50}}}
        self.tavily.return_value = (dict(results=[
            dict(url="https://books.org/tags", title="Book Tags",
                 raw_content="[Art](/tags/art) [History](/tags/history) [Poetry](/tags/poetry)"),
            dict(url="https://art.org/topics", title="Art Topics",
                 raw_content="[Ink](/topics/ink) [Design](/topics/design) [Oil](/topics/oil)"),
            dict(url="https://unlisted.org/tags/poetry", title="Poetry tags", content="Poetry"),
            dict(url="https://help.books.org/guide", title="How to use tags", content="Help"),
        ]), {})
        opts = dict(tab="tavily", topic="catalog", rounds="5", keyword=KW, api_key=key)
        page = self.post("tavily_once", **opts)
        for label in ("公開標籤目錄 · 1", "公開主題目錄 · 1", "主查完成 5 / 5 輪",
                      'href="https://books.org/tags" target="_blank" rel="noopener noreferrer"',
                      'aria-label="art.org · 開啟目錄"'):
            self.assertIn(label, page)
        for phrase in ("unlisted.org", "help.books.org", "/tags/poetry", "新增媒體帳號", "官方明列的標籤頁"):
            self.assertNotIn(phrase, page)
        scoped = self.visit(PATH + "?client=other&tab=tavily&topic=catalog&top=100")
        switch = scoped.split('class="host-switch"', 1)[1].split('</form>', 1)[0]
        self.assertIn('name="topic" value="catalog"', switch)
        self.assertIn('name="top" value="100"', switch)
        self.assertIn("公開標籤目錄 · 1", scoped)
        self.assertIn("本批未達門檻或缺少外鏈資料 · 1", scoped)
        self.assertNotIn("公開主題目錄 · 1", scoped)
        self.assertIn("5 分鐘", self.post("tavily_once", **opts))
        self.assertEqual(self.tavily.call_count, 5)
        requests = [c.kwargs["json_body"] for c in self.tavily.call_args_list]
        self.assertEqual(len({r["query"] for r in requests}), 5)
        self.assertTrue(all(r["search_depth"] == "basic" and not r["auto_parameters"] for r in requests))
        self.assertIn("books.org", requests[1]["exclude_domains"])
        self.assertNotIn(KW, str(requests))
        self.assertNotIn(key, "\n".join(self.app.store.conn.iterdump()))
        self.assertFalse(tavily_grant.stored(self.cfg))
        for backend in (self.usage, self.search, self.probe, self.discover):
            backend.assert_not_called()

    def test_tavily_once_rejects_invalid_scope_key_and_request_budget_before_search(self):
        form = dict(tab="tavily", topic="mixed", rounds="3", api_key="tvly-" + KEY)
        page = self.visit(PATH + "?client=t&tab=tavily&topic=mixed")
        self.assertIn('name="action" value="tavily_once"', page)
        self.assertIn('name="rounds"', page)
        self.post("tavily_once", 403, origin="https://other.example", **form)
        for change in (dict(csrf="expired"), dict(topic=KW), dict(api_key=KEY), dict(api_key="")):
            self.post("tavily_once", 400, **{**form, **change})
        for rounds in ("0", "2", "6", "-1", "3.5", "abc"):
            self.post("tavily_once", 400, **dict(form, rounds=rounds))
            self.post("tavily_keyless", 400, tab="tavily", topic="mixed", rounds=rounds)
        self.tavily.assert_not_called()
        self.usage.assert_not_called()
        self.assertFalse(tavily_grant.stored(self.cfg))

    def test_tavily_once_five_rounds_limit_supplements_and_never_store_credentials(self):
        key = "tvly-" + KEY
        sites = [f"builder{i}.org" for i in range(5)]
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": "2026-12-17", "ranks": {d: dict(rank=i + 1, subnets=132) for i, d in enumerate(sites)}}
        responses = []
        for domain in sites:
            main = dict(title="Create a public website", url=f"https://{domain}/",
                        raw_content=f"Publish a website at yourname.{domain}. {SECRET}")
            guide = dict(title="Website builder", url=f"https://{domain}/help",
                         raw_content="[Create your website](/start)")
            responses.extend([(dict(results=[main]), {}), (dict(results=[guide]), {})])
        self.tavily.side_effect = responses
        page = self.post("tavily_once", tab="tavily", topic="mixed", keyword=KW, rounds="5", api_key=key)
        self.assertEqual(self.tavily.call_count, 10)
        calls = self.tavily.call_args_list
        bodies = [c.kwargs["json_body"] for c in calls]
        self.assertEqual(len({body["query"] for body in bodies[::2]}), 5)
        for call, body in zip(calls, bodies):
            self.assertEqual(call.kwargs["token"], key)
            self.assertEqual(body["search_depth"], "basic")
            for private in (KW, KEY, SECRET):
                self.assertNotIn(private, str(body))
        for domain, supplement in zip(sites, bodies[1::2]):
            self.assertEqual(supplement["include_domains"], [domain])
            self.assertEqual(page.count(f'href="https://{domain}/start"'), 1)
        report = host_tavily.overview(self.cfg, self.app.store, "mixed")
        self.assertEqual((report["planned"], len(report["rounds"]), report["scan"]["requests"]), (5, 5, 10))
        self.assertFalse(tavily_grant.stored(self.cfg))
        self.usage.assert_not_called()
        self.probe.assert_not_called()
        stored = "\n".join(self.app.store.conn.iterdump())
        for private in (KEY, SECRET):
            self.assertNotIn(private, stored)

    def test_keyless_rounds_merge_sources_keep_older_buttons_and_share_the_cooldown(self):
        sites = ["builderone.org", "buildertwo.org", "builderthree.org"]
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": "2026-12-17", "ranks": {d: dict(rank=100, subnets=145) for d in sites}}
        first, second, later = [dict(
            title="Create a public website", url=f"https://{d}/",
            raw_content=f"Publish your website at yourname.{d}. [Get started](/register)") for d in sites]
        self.tavily.side_effect = [(dict(results=rows), {}) for rows in ([first], [first, second], [second], [later])]
        form = dict(tab="tavily", topic="mixed", keyword=KW)
        saved, once = "tvly-saved-" + KEY, "tvly-once-" + KEY
        self.post("save_tavily", api_key=saved, **form)
        page = self.post("tavily_keyless", rounds="3", **form)
        for d in sites[:2]:
            self.assertEqual(page.count(f'href="https://{d}/register"'), 1)
        report = host_tavily.overview(self.cfg, self.app.store, "mixed")
        self.assertEqual(report["sources"], 2)
        self.assertEqual([row["added"] for row in report["rounds"]], [1, 1, 0])
        self.assertIn("5 分鐘", self.post("tavily_once", rounds="1", api_key=once, **form))
        self.assertEqual(self.tavily.call_count, 3)
        queries = [c.kwargs["json_body"]["query"] for c in self.tavily.call_args_list]
        self.assertEqual(len(set(queries)), 3)
        self.assertEqual([r["query"] for r in report["rounds"]], queries)
        for call in self.tavily.call_args_list:
            self.assertEqual(call.kwargs["headers"]["X-Tavily-Access-Mode"], "keyless")
            self.assertNotIn("token", call.kwargs)
            self.assertNotIn(KW, str(call))
        with self.app.store.conn:
            self.app.store.conn.execute("UPDATE builder_search SET fetched_at='2000-01-01T00:00:00'")
        page = self.post("tavily_once", rounds="1", api_key=once, **form)
        self.assertEqual(self.tavily.call_count, 4)
        self.assertEqual(self.tavily.call_args.kwargs["token"], once)
        body = self.tavily.call_args.kwargs["json_body"]
        self.assertNotIn(body["query"], queries)
        self.assertTrue(set(sites[:2]).issubset(body["exclude_domains"]))
        self.assertEqual(tavily_grant.key(self.cfg), saved)
        for d in sites:
            self.assertEqual(page.count(f'href="https://{d}/register"'), 1)
        self.assertFalse(self.app.planner.tasks("t"))

    def test_tavily_once_rate_limit_keeps_completed_rounds_and_stops(self):
        self.tavily.side_effect = [self.tavily.return_value, APIError(429, {"detail": KEY + SECRET})]
        page = self.post("tavily_once", tab="tavily", topic="mixed", rounds="3", api_key="tvly-" + KEY)
        self.assertIn("news.org", page)
        self.assertEqual(self.tavily.call_count, 2)
        report = host_tavily.overview(self.cfg, self.app.store, "mixed")
        self.assertTrue(report["scan"]["partial"])
        self.assertEqual((report["planned"], report["scan"]["requests"]), (3, 2))
        self.assertFalse(tavily_grant.stored(self.cfg))
        for private in (KEY, SECRET):
            self.assertNotIn(private, str(report))

    def test_tavily_once_rejected_key_never_falls_back_to_the_saved_account(self):
        form = dict(tab="tavily", topic="mixed", rounds="3")
        saved, once = "tvly-saved-" + KEY, "tvly-once-" + KEY
        self.post("save_tavily", api_key=saved, **form)
        self.tavily.side_effect = APIError(401, {"detail": SECRET + once})
        self.post("tavily_once", 400, api_key=once, **form)
        self.tavily.assert_called_once()
        self.assertEqual(self.tavily.call_args.kwargs["token"], once)
        self.assertEqual(tavily_grant.key(self.cfg), saved)
        self.assertNotIn(once, "\n".join(self.app.store.conn.iterdump()))

    def test_official_tags_only_shows_help_links_and_separates_other_formats(self):
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": "2026-12-17", "ranks": {d: dict(rank=300, subnets=150)
                                               for d in ("postboard.org", "examplehub.com")}}
        help_url = "https://help.postboard.org/guide/tagging-posts"
        unrelated = "https://examplehub.com/quotes/tag/not-a-guide"
        page = dict(title="Add tags to posts", url=help_url, content=(
            "Add tags to posts in the editor. Your public posts appear on the public tag page."))
        feed = dict(page, url="https://examplehub.com/help/using-hashtags",
                    content="Use hashtags on your public posts. Your posts will appear in the hashtag feed.")
        self.tavily.return_value = (dict(results=[page, feed, dict(page, url=unrelated)]), {})
        opts = dict(tab="tavily", topic="tags", rounds="5", keyword=KW, api_key="tvly-" + KEY)
        body = self.post("tavily_once", **opts)
        self.assertIn("5 輪 · 最多 5 點", body)
        self.assertNotIn("5 輪 · 最多 10 點", body)
        self.assertIn("官方明列的標籤頁 · 1", body)
        self.assertIn("其他公開標籤功能 · 1", body)
        self.assertEqual(body.count('href="' + help_url + '"'), 1)
        self.assertNotIn(unrelated, body)
        self.assertNotIn("其他符合門檻的內建入口", body)
        self.assertNotIn("新平台建頁入口", body)
        self.assertNotIn(unrelated, "\n".join(self.app.store.conn.iterdump()))
        self.assertIn("5 分鐘", self.post("tavily_once", **opts))
        self.assertEqual(self.tavily.call_count, 5)
        self.assertFalse(tavily_grant.stored(self.cfg))
        for call in self.tavily.call_args_list:
            data = call.kwargs["json_body"]
            self.assertNotIn(KW, str(data))
            self.assertNotIn("include_domains", data)
        self.probe.assert_not_called()
        self.usage.assert_not_called()

    def test_tavily_concurrent_clicks_and_account_errors(self):
        self.post("save_tavily", api_key="tvly-" + KEY, tab="tavily")
        options = dict(tab="tavily", topic="zh")
        def second_request(*args, **kwargs):
            self.assertFalse(self.app.lock._is_owned())
            self.assertIn("正在處理相同的要求", self.post("tavily_search", 400, **options))
            raise APIError(429, {"error": SECRET + KEY})
        self.tavily.side_effect = second_request
        self.assertIn("查詢受限", self.post("tavily_search", 400, **options))
        self.tavily.assert_called_once()
        self.tavily.side_effect = None
        self.assertIn("news.org", self.post("tavily_search", **options))
        self.assertIn("news.org", self.visit(PATH + "?client=other&tab=tavily&topic=zh"))
        self.assertNotIn("news.org", self.visit(PATH + "?client=other&tab=tavily&topic=en"))

    def test_entry_filter_round_trip_uses_cached_results_and_static_official_link(self):
        ref = self.stub("serpwatch.host_reference.lookup")
        ref.return_value = {"updated": "2026-12-17T10:00:00", "ranks": {
            "unknown.org": {"rank": 1, "subnets": 8000}, "blogspot.com": {"rank": 5, "subnets": 1000},
            "tilda.ws": {"rank": 500, "subnets": 100}}}
        self.tavily.return_value = ({"results": [
            dict(title="平台比較", content="Tilda Publishing 和 Blogger", url="https://unknown.org/create"),
            dict(title="平台說明", url="https://help.tilda.cc/published")
        ]}, {})
        form = dict(tab="tavily", topic="zh", top="100")
        self.post("save_tavily", api_key="tvly-" + KEY, **form)
        self.post("tavily_search", 400, **dict(form, top="5"))
        self.tavily.assert_not_called()
        page = self.post("tavily_search", **form)
        self.assertIn('<option value="100" selected>', page)
        self.assertIn('搜尋符合條件的建頁入口 · 1', page)
        main = page.split('class="card entry-main">', 1)[1].split('</section>', 1)[0]
        self.assertIn('class="btn entry-go" href="https://www.blogger.com/"', main)
        self.assertNotIn('class="btn entry-go" href="https://unknown.org/', page)
        self.assertNotIn('tilda.ws', main)
        self.assertIn('<details class="card entry-fold"><summary>待核實的搜尋來源 · 1', page)
        again = self.post("tavily_search", **form)
        self.assertIn('搜尋符合條件的建頁入口 · 1', again)
        page = self.visit(PATH + "?client=t&tab=tavily&topic=zh&top=1000")
        self.assertIn("搜尋符合條件的建頁入口 · 2", page)
        self.visit(PATH + "?client=t&tab=tavily&topic=zh&top=-1", code=400)
        self.tavily.assert_called_once()
        self.search.assert_not_called()
        self.probe.assert_not_called()

    def test_public_reference_is_opt_in_and_requires_csrf(self):
        update = self.stub("serpwatch.host_reference.update")
        self.visit(PATH + "?client=t&tab=tavily")
        self.post("majestic", 400, tab="tavily", csrf="invalid")
        update.assert_not_called()
        self.assertIn("已更新 Majestic Million", self.post("majestic", tab="tavily"))
        update.assert_called_once_with(self.app.cfg)
        self.account.assert_not_called()
        self.usage.assert_not_called()
        self.tavily.assert_not_called()

    def test_non_catalog_tavily_entry_button_and_reuse_across_cutoffs(self):
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": "2026-12-17T00:00:00", "ranks": {"brandmaker.org": {"rank": 307, "subnets": 1337}}}
        self.tavily.return_value = ({"results": [dict(
            title="Official website builder", url="https://brandmaker.org/",
            raw_content="Create and publish a public website at yourname.brandmaker.org. [Get started](/register)"
        )]}, {})
        form = dict(tab="tavily", topic="profile")
        self.post("save_tavily", api_key="tvly-" + KEY, **form)
        page = self.post("tavily_search", **form)
        self.assertIn("新平台建頁入口 · 1", page)
        self.assertIn('class="btn entry-go" href="https://brandmaker.org/register"', page)
        self.assertIn("1,337 個引用子網", page)
        self.assertIn('新平台建頁入口 · 0', self.visit(PATH + '?client=t&tab=tavily&topic=profile&top=100'))
        self.assertIn('新平台建頁入口 · 1', self.visit(PATH + '?client=t&tab=tavily&topic=profile&top=1000'))
        self.tavily.assert_called_once()
        self.probe.assert_not_called()
        self.assertFalse(self.app.planner.tasks("t"))

    def test_repeated_clicks_while_waiting_for_search_cannot_issue_a_second_query(self):
        self.post("save_key", api_key=KEY)

        def while_searching(term):
            if self.search.call_count != 1:
                raise AssertionError("不應再次送出查詢")
            self.assertFalse(self.app.lock._is_owned())
            page = self.post("refresh", 400, keyword=term)
            self.assertIn("正在處理相同的要求", page)
            return self.serp({4: (URL, "自有頁面")})

        self.search.side_effect = while_searching
        self.post("refresh", keyword=KW)
        self.search.assert_called_once_with(KW)
        self.assertEqual(len(self.app.store.runs("t", KW, 10)), 1)

    def test_track_requires_ownership_and_health_uses_only_same_client_task_url(self):
        track = dict(url=URL, track_keyword=KW, owned="1")
        for change in (dict(owned=""), dict(track_keyword="inactive"), dict(url="https://other.example/"),
                       dict(url=URL + "?signature=" + SECRET)):
            self.post("track", 400, **{**track, **change})
        self.assertFalse(self.app.planner.tasks("t"))
        self.post("save_key", api_key=KEY)
        self.post("refresh", keyword=KW)
        self.save(self.serp({9: (URL, "未來的快照")}), "2999-01-01T12:00:00")
        page = self.post("track", **track)
        self.assertIn(">#4<", page)
        self.assertNotIn(">#9<", page)
        self.post("track", **track)
        task, = self.app.planner.tasks("t")
        self.assertEqual((task["keyword"], task["url"], task["tracking"], task["start_rank"]),
                         (KW, URL, 1, 4))
        self.assertFalse(self.app.planner.tasks("other"))
        self.assertNotIn(URL, self.visit(PATH + "?client=other&tab=tracked"))
        task_id = task["id"]
        self.post("health", 400, task=task_id, client="other")
        self.post("health", 400, task=task_id, csrf="wrong")
        self.post("health", 400, task="invalid")
        self.probe.assert_not_called()
        page = self.post("health", task=task_id, url="https://other.example/")
        self.assertIn("HTTP 404", page)
        self.probe.assert_called_once_with(URL)
        self.assertEqual(self.app.planner.get(task_id)["tracking"], 1)
