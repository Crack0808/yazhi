"""從 CLI 入口測試建頁平台分析。使用暫存資料庫及合成回應，不讀本機授權、不對外查詢。"""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from unittest.mock import call, patch

from serpwatch.__main__ import main
from serpwatch.direct_http import APIError
from serpwatch.providers import SerpPage
from test_core import Base, KW


NOW = datetime(2026, 12, 16, 9, 10, 11)
OTHER = "第二個監控詞"
URL = "https://demo-product.wordpress.com/about"
KEY = "private-test-key"
PRIVATE = "private-upstream-detail"


def binding(qid="Q1", label="Builder", site="https://www.builder.org/"):
    return {"item": {"type": "uri", "value": "http://www.wikidata.org/entity/" + qid},
            "label": {"type": "literal", "value": label, "xml:lang": "en"},
            "site": {"type": "uri", "value": site}}


def tag_help(domain="creativehub.org"):
    return dict(title="Tagging your posts – Help Center",
                url=f"https://help.{domain}/articles/42-tagging-posts",
                content="Add tags to your own posts in the editor. A public tag page lists all public posts with that tag.")


def catalog_page(domain="bookhub.org", kind="tags"):
    links = " ".join(f"[{word}](/{kind}/{word.lower()})" for word in ("Poetry", "Fiction", "Art", "History"))
    return dict(title=f"Browse popular {kind}", url=f"https://{domain}/{kind}",
                raw_content=f"# Popular {kind}\n{links}")


def author_help(domain="bookhub.org", path="/posts/new"):
    return dict(title="Create tags for your posts", url=f"https://help.{domain}/guide/post-tags",
                raw_content="Create a new tag for your own blog post. A public tag page is automatically created "
                            f"for each tag on your blog and lists all your published posts. [Write a post](https://{domain}{path})")


def sitewide_help():
    return dict(title="Tagging posts", url="https://help.bookhub.org/guide/tagging-posts",
                raw_content="Add your own tags to your public posts. The public tag page shows posts from all "
                            "users across the platform with the same tag.")


class HostSearchCommandTests(Base):
    def setUp(self):
        super().setUp()
        self.clock = self.stub("serpwatch.host_search.datetime")
        self.clock.now.return_value = NOW
        self.stub("serpwatch.hosts.datetime").now.side_effect = self.clock.now
        self.key = self.stub("serpwatch.host_search.search_grant.key")
        self.key.return_value = KEY
        self.lookup = self.stub("serpwatch.host_directory.request")
        self.lookup.return_value = ({"results": {"bindings": [binding()]}}, {})
        self.provider = self.stub("serpwatch.host_search.SerpApiProvider")
        self.search = self.provider.return_value.search
        self.page = self.serp({3: (URL, "頁面標題")})
        self.search.return_value = self.page

    def stub(self, path):
        stub = patch(path)
        self.addCleanup(stub.stop)
        return stub.start()

    def invoke(self, *argv, code=0):
        output, errors = io.StringIO(), io.StringIO()
        status = 0
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                main(["--config", str(self.cfg_path), "hosts", *argv])
            except SystemExit as exc:
                if isinstance(exc.code, str):
                    errors.write(exc.code)
                    status = 1
                else:
                    status = exc.code
        text, log = output.getvalue(), errors.getvalue()
        self.assertNotIn(KEY, text + log)
        self.assertNotIn(PRIVATE, text + log)
        self.assertEqual(status, code, log)
        return text, log

    def result(self, *options, code=0):
        text, log = self.invoke("--client", "t", "--json", *options, code=code)
        self.assertEqual(log, "")
        return json.loads(text)

    def test_default_uses_only_local_real_monitored_snapshots(self):
        for client, term, source, position in (("t", KW, "serpapi", 6), ("t", KW, "demo", 1),
                                                ("other", KW, "serpapi", 2), ("t", OTHER, "serpapi", 3)):
            self.store.save_run(client, term, self.serp({position: (URL, PRIVATE)}), source, NOW.isoformat())
        before = list(self.store.conn.iterdump())
        data = self.result()
        self.assertEqual((data["snapshots"], data["days"], data["errors"]), (1, 7, []))
        site = data["platforms"][0]
        self.assertEqual((site["id"], site["latest"], site["best"]), ("wordpress", 6, 6))
        text, err = self.invoke("--client", "t", "--keyword", KW, "--days", "3")
        self.assertIn(KW, text)
        self.assertIn("WordPress.com", text)
        self.assertEqual(err, "")
        self.assertEqual(before, list(self.store.conn.iterdump()))
        self.lookup.assert_not_called()
        self.key.assert_not_called()
        self.provider.assert_not_called()

    def test_discover_deduplicates_and_filters_built_in_services(self):
        self.lookup.return_value = ({"results": {"bindings": [
            binding(), binding(), binding("Q2", "Builder", "https://builder.org/about"),
            binding("Q3", "Other name", "https://wordpress.com/"),
            binding("Q4", "weebly", "https://alternate.org/"),
            binding("Q5", "Official", "https://notion.so/"),
        ]}}, {})
        first = self.result("--discover")
        self.assertTrue(first["directory"]["updated"])
        tools = first["directory"]["tools"]
        self.assertEqual(len(tools), 1)
        self.assertEqual((tools[0]["id"], tools[0]["name"], tools[0]["domain"]), ("Q1", "Builder", "builder.org"))
        self.assertEqual(self.result()["directory"], first["directory"])
        text, _ = self.invoke("--client", "t")
        self.assertIn("https://www.wikidata.org/wiki/Q1", text)
        self.lookup.assert_called_once()
        self.assertNotIn(KW, str(self.lookup.call_args))
        self.key.assert_not_called()
        self.provider.assert_not_called()
        self.assertEqual(self.store.runs("t", KW, 1), [])

    def test_tavily_scopes_and_domain_evidence_are_independent_of_serpapi(self):
        token = "tvly-" + KEY
        self.stub("serpwatch.tavily_grant.key").return_value = token
        service = self.stub("serpwatch.host_tavily.request")
        service.return_value = ({"results": [
            {"title": "Create a website", "url": "https://support.google.com/sites/answer/123?hl=en#step", "score": 0.91},
            {"title": "Free websites", "url": "https://www.wordpress.com/support/", "score": 0.89},
            {"title": "More", "url": "https://wordpress.com/setup/", "score": 0.86},
            {"title": "Wrong host", "url": "https://support.google.com.evil.org/sites/answer/123"},
            {"title": "A software review", "url": "https://compare.org/sites?key=foo", "score": float("nan")},
            {"title": "Intranet", "url": "https://127.0.0.1/"},
            {"title": "Userinfo", "url": "https://user@notion.com/"},
            {"title": "Wrong scheme", "url": "http://notion.com/"},
            {"title": "Credential " + token, "url": "https://ignored.org/"},
            {"title": "Secret", "url": "https://ignored.org/"+token},
            {"title": "Bad", "url": "https://[::1/"},
            {"title": "Private", "url": "https://other.local/"},
            None, 123
        ]}, {})
        reference = self.stub("serpwatch.host_reference.lookup")
        reference.return_value = {"updated": NOW.isoformat(), "ranks": {
            "wordpress.com": {"rank": 42, "subnets": 1000}, "google.com": {"rank": 1, "subnets": 2000},
            "compare.org": {"rank": 15, "subnets": 500}}}
        with patch("serpwatch.host_reference.update") as update:
            data = self.result("--tavily", "--keyword", KW, "--majestic")
            update.assert_called_once()
        hosts = data["tavily"]
        self.assertEqual(data["snapshots"], 0)
        self.assertEqual(hosts["sources"], 4)
        self.assertEqual(hosts["topic"], "zh")
        self.assertEqual([(r["domain"], r["rank"]) for r in hosts["matches"]],
                         [("wordpress.com", 42), ("sites.google.com", None)])
        self.assertEqual(hosts["matches"][1]["source"]["url"], "https://support.google.com/sites/answer/123")
        self.assertEqual(hosts["candidates"][0]["url"], "https://compare.org/sites")
        self.assertIsNone(hosts["candidates"][0]["score"])
        self.assertEqual(hosts["candidates"][0]["rank"], 15)
        self.assertEqual(hosts["candidates"][1]["domain"], "support.google.com.evil.org")
        self.assertEqual(service.call_args.args, ("POST", "https://api.tavily.com/search"))
        self.assertEqual(service.call_args.kwargs["token"], token)
        body = service.call_args.kwargs["json_body"]
        self.assertEqual(body["search_depth"], "basic")
        self.assertFalse(body["auto_parameters"])
        self.assertNotIn(KW, str(body))
        self.assertNotIn(token, str(body))
        self.assertEqual(self.result("--tavily", "zh")["tavily"], hosts)
        service.assert_called_once()
        self.assertEqual(self.result("--tavily", "en")["tavily"]["topic"], "en")
        self.assertEqual(service.call_count, 2)
        self.key.assert_not_called()
        self.search.assert_not_called()
        self.lookup.assert_not_called()
        self.assertFalse(self.store.runs("t", KW, 5))

    def test_tavily_failure_and_malformed_response_preserve_previous_results(self):
        grant = self.stub("serpwatch.tavily_grant.key")
        grant.return_value = ""
        query = self.stub("serpwatch.host_tavily.request")
        self.assertIn("Tavily", self.result("--tavily", code=1)["errors"][0])
        query.assert_not_called()
        grant.return_value = "tvly-" + KEY
        query.return_value = ({"results": [{"url": "https://help.tilda.cc/published", "title": "Publish"}]}, {})
        first = self.result("--tavily", "article")["tavily"]
        query.side_effect = [APIError(401, {"detail": PRIVATE}), RuntimeError(KEY), ({"results": []}, {}),
                             ({"results": "bad"}, {}), ({"error": PRIVATE}, {})]
        with patch("serpwatch.host_tavily.recent", return_value=False):
            for _ in range(5):
                self.assertEqual(self.result("--tavily", "article", code=1)["tavily"], first)
        self.assertEqual(self.result()["tavily"], first)

    def test_explicit_keyless_tavily_does_not_read_account_credentials(self):
        key = self.stub("serpwatch.tavily_grant.key")
        lookup = self.stub("serpwatch.host_tavily.request")
        lookup.side_effect = [
            APIError(429, {"error": {"retry_after_seconds": 60, "message": PRIVATE}}),
            ({"results": [dict(title="Create a public website", url="https://pageflower.org/",
                               raw_content="Your website at yourname.pageflower.org [Get started](/register)")]}, {})]
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": NOW.isoformat(), "ranks": {"pageflower.org": {"rank": 900, "subnets": 948}}}
        self.assertIn("60 秒", self.result("--tavily", "--keyless", code=1)["errors"][0])
        result = self.result("--tavily", "--keyless")
        self.assertEqual(result["tavily"]["new_platforms"][0]["entry"], "https://pageflower.org/register")
        for args in lookup.call_args_list:
            self.assertNotIn("token",args.kwargs)
            self.assertEqual(args.kwargs["headers"], {"X-Tavily-Access-Mode":"keyless"})
        key.assert_not_called()

    def test_cli_shortlist_applies_cutoff_without_another_request(self):
        self.stub("serpwatch.tavily_grant.key").return_value = "tvly-" + KEY
        service = self.stub("serpwatch.host_tavily.request")
        service.return_value = ({"results": [{"url": "https://review.org/s", "title": "Wix", "content": "HackMD"}]}, {})
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": NOW.isoformat(), "ranks": {"wixsite.com": {"rank": 80, "subnets": 1000},
                                                   "hackmd.io": {"rank": 900, "subnets": 100}}}
        data = self.result("--tavily", "article", "--top", "100")["tavily"]
        self.assertEqual([row["entry"] for row in data["shortlist"]], ["https://www.wix.com/website/templates"])
        text, _ = self.invoke("--client", "t", "--top", "1000")
        self.assertIn("符合條件的建頁入口 2 個", text)
        self.assertIn("https://hackmd.io/?nav=overview", text)
        service.assert_called_once()

    def test_multi_round_cli_reuses_snapshot_and_requires_explicit_search(self):
        request = self.stub("serpwatch.host_tavily.request")
        request.return_value = (dict(results=[dict(title="News", url="https://news.org/")]), {})
        self.invoke("--client", "t", "--rounds", "3", code=1)
        self.invoke("--client", "t", "--tavily", "mixed", "--rounds", "9", code=2)
        request.assert_not_called()
        info = self.result("--tavily", "mixed", "--keyless", "--rounds", "5")["tavily"]
        self.assertEqual(len(set(r["query"] for r in info["rounds"])), 5)
        self.assertEqual(info["sources"], 1)
        text, _ = self.invoke("--client", "t", "--tavily", "mixed", "--keyless")
        self.assertIn("第 5 輪", text)
        self.assertEqual(request.call_count, 5)

    def test_tags_only_lists_official_help_and_uses_one_basic_request_per_round(self):
        key = self.stub("serpwatch.tavily_grant.key")
        request = self.stub("serpwatch.host_tavily.request")
        request.return_value = (dict(results=[tag_help(), dict(title="Create a site", url="https://wordpress.com/"),
                                              dict(tag_help(), url="https://review.org/blog/tagging-posts")]), {})
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": NOW.isoformat(), "ranks": {"creativehub.org": {"rank": 900, "subnets": 300},
                                                   "wordpress.com": {"rank": 80, "subnets": 1000}}}
        options = ("--tavily", "tags", "--keyless")
        info = self.result(*options, "--rounds", "5", "--top", "100")["tavily"]
        self.assertEqual(info["topic"], "tags")
        self.assertEqual(info["scan"]["requests"], 5)
        self.assertFalse(any(r["supplement"] for r in info["rounds"]))
        self.assertEqual(len({r["query"] for r in info["rounds"]}), 5)
        self.assertEqual([info[k] for k in ("shortlist", "other", "candidates")], [[], [], []])
        site, = info["matches"]
        self.assertEqual((site["domain"], site["rank"]), ("creativehub.org", 900))
        self.assertEqual(site["entry"], tag_help()["url"])
        self.assertEqual(site["guide"], site["entry"])
        self.assertFalse(site["qualified"])
        self.assertNotIn("review.org", str(info))
        self.assertNotIn("wordpress.com", str(info))
        text, _ = self.invoke("--client", "t", *options, "--top", "1000")
        self.assertIn("官方標籤功能", text)
        self.assertIn("平台主網域", text)
        self.assertIn("符合門檻的官方說明 1 筆", text)
        self.assertIn("第 5 輪", text)
        self.assertEqual(text.count(site["entry"]), 1)
        self.assertNotIn("建頁", text)
        self.assertNotIn("WordPress", text)
        self.assertEqual(request.call_count, 5)
        for req in request.call_args_list:
            self.assertEqual(req.kwargs["json_body"]["search_depth"], "basic")
            self.assertNotIn(KW, str(req.kwargs))
        key.assert_not_called()
        self.key.assert_not_called()
        self.lookup.assert_not_called()

    def test_tags_requires_both_guides_and_labels_separate_documents(self):
        author = dict(tag_help(), content="Add tags to your own posts in the editor.")
        public = dict(tag_help(), url="https://help.creativehub.org/articles/43-browsing-tags",
                      title="Browsing tags – Help Center",
                      content="A public tag page lists all public posts with that tag.")
        request = self.stub("serpwatch.host_tavily.request")
        request.side_effect = [({"results": [author]}, {}), ({"results": [author, public]}, {})]
        args = ("--client", "t", "--tavily", "tags", "--keyless")
        text, _ = self.invoke(*args)
        self.assertIn("本批未找到", text)
        self.assertNotIn(author["url"], text)
        self.assertNotIn("WordPress", text)
        with patch("serpwatch.host_tavily.recent", return_value=False):
            text, _ = self.invoke(*args)
        self.assertIn("官方操作說明  " + author["url"], text)
        self.assertIn("公開彙整說明  " + public["url"], text)
        self.assertEqual(request.call_count, 2)

    def test_tag_history_and_partial_batch_keep_other_cli_actions_available(self):
        request = self.stub("serpwatch.host_tavily.request")
        request.side_effect = [({"results": [tag_help()]}, {}), ({"results": [tag_help("writerhub.org")]}, {}),
                               APIError(429, {"error": PRIVATE})]
        options = ("--tavily", "tags", "--keyless")
        first = self.result(*options)["tavily"]
        self.assertEqual(first["scan"]["requests"], 1)
        with patch("serpwatch.host_tavily.recent", return_value=False):
            text, _ = self.invoke("--client", "t", *options, "--rounds", "3")
        self.assertIn("部分搜尋未完成", text)
        self.assertIn("尚無外鏈資料", text)
        self.assertIn(tag_help("writerhub.org")["url"], text)
        self.assertIn(tag_help()["url"], text.split("先前找到的官方說明")[1])
        self.assertNotIn("補查", text)
        text, _ = self.invoke("--client", "t", "--discover", "--refresh")
        self.assertIn("WordPress.com", text)
        self.assertIn("builder.org", text)
        self.assertEqual(request.call_count, 3)
        self.search.assert_called_once_with(KW)
        self.lookup.assert_called_once()

    def test_catalog_only_lists_directory_homepages_and_reuses_basic_search(self):
        key = self.stub("serpwatch.tavily_grant.key")
        request = self.stub("serpwatch.host_tavily.request")
        tags, topics = catalog_page(), catalog_page("artbooks.org", "topics")
        request.return_value = ({"results": [
            tags, topics, tag_help(), dict(title="Create a site", url="https://wordpress.com/"),
            dict(tags, url="https://single.org/tags/poetry"),
            dict(tags, url="https://searchhub.org/tags?q=poetry"),
            dict(tags, url="https://templatehub.org/tags/{tag}"),
            dict(tags, url="https://emptyhub.org/tags", raw_content=""),
        ]}, {})
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": NOW.isoformat(), "ranks": {"bookhub.org": {"rank": 100, "subnets": 900},
                                                 "artbooks.org": {"rank": 101, "subnets": 800}}}
        options = ("--tavily", "catalog", "--keyless")
        data = self.result(*options, "--rounds", "5", "--top", "100")
        info = data["tavily"]
        self.assertEqual((info["topic"], info["planned"], info["scan"]["requests"]), ("catalog", 5, 5))
        self.assertEqual(len({r["query"] for r in info["rounds"]}), 5)
        self.assertFalse(any(r["supplement"] for r in info["rounds"]))
        self.assertEqual([data["platforms"], data["directory"]["tools"], info["other"], info["candidates"]],
                         [[], [], [], []])
        self.assertEqual([(s["kind"], s["entry"], s["title"]) for s in info["matches"]],
                         [("tags", tags["url"], tags["title"]), ("topics", topics["url"], topics["title"])])
        self.assertEqual(info["shortlist"], info["matches"][:1])
        text, _ = self.invoke("--client", "t", *options, "--top", "1000")
        self.assertIn("目錄所在網域", text)
        self.assertIn("本批符合門檻的目錄 2 筆", text)
        self.assertIn("第 5 輪", text)
        self.assertIn("標籤目錄 · " + tags["title"], text)
        self.assertIn("主題目錄 · " + topics["title"], text)
        for page in (tags, topics):
            self.assertEqual(text.count(page["url"]), 1)
        for excluded in ("WordPress", "建頁", "補查", "待核實", "creativehub.org", "wordpress.com",
                         "single.org", "searchhub.org", "templatehub.org", "emptyhub.org", "/poetry"):
            self.assertNotIn(excluded, text + str(data))
        self.assertEqual(request.call_count, 5)
        for req in request.call_args_list:
            self.assertEqual(req.kwargs["json_body"]["search_depth"], "basic")
            self.assertNotIn(KW, str(req.kwargs))
        key.assert_not_called()
        self.key.assert_not_called()
        self.lookup.assert_not_called()

    def test_catalog_history_stays_separate_from_help_and_explicit_actions(self):
        request = self.stub("serpwatch.host_tavily.request")
        request.side_effect = [({"results": [tag_help()]}, {}), ({"results": [catalog_page()]}, {}),
                               ({"results": [tag_help()]}, {}), APIError(429, {"error": PRIVATE})]
        self.result("--tavily", "tags", "--keyless")
        options = ("--tavily", "catalog", "--keyless")
        text, _ = self.invoke("--client", "t", *options)
        self.assertIn("尚無外鏈資料", text)
        self.assertIn("本批未達門檻或缺少外鏈資料", text)
        self.assertIn(catalog_page()["url"], text)
        with patch("serpwatch.host_tavily.recent", return_value=False):
            text, _ = self.invoke("--client", "t", *options, "--rounds", "3")
        self.assertIn("部分搜尋未完成", text)
        self.assertIn("本批未找到", text)
        self.assertIn(catalog_page()["url"], text.split("先前找到的目錄")[1])
        self.assertNotIn(tag_help()["url"], text)
        self.assertIn("bookhub.org", request.call_args.kwargs["json_body"]["exclude_domains"])
        full = self.result(*options, "--discover", "--refresh")
        self.assertTrue(full["platforms"])
        self.assertTrue(full["directory"]["tools"])
        cached = self.result(*options)
        self.assertFalse(cached["directory"]["tools"])
        self.assertFalse(cached["tavily"]["matches"])
        self.assertEqual(cached["tavily"]["history"][0]["entry"], catalog_page()["url"])
        text, _ = self.invoke("--client", "t")
        self.assertIn("WordPress.com", text)
        self.assertIn("builder.org", text)
        self.assertEqual(request.call_count, 4)
        self.search.assert_called_once_with(KW)
        self.lookup.assert_called_once()

    def test_authors_only_lists_article_editors_and_reuses_basic_search(self):
        key = self.stub("serpwatch.tavily_grant.key")
        request = self.stub("serpwatch.host_tavily.request")
        guide = author_help()
        request.return_value = ({"results": [
            guide, tag_help(), catalog_page("artbooks.org"), author_help("taghub.org", "/tags/new"),
            author_help("queryhub.org", "/posts/new?tag=poetry"),
        ]}, {})
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": NOW.isoformat(), "ranks": {"bookhub.org": {"rank": 101, "subnets": 900}}}
        options = ("--tavily", "authors", "--keyless")
        data = self.result(*options, "--rounds", "3", "--top", "100", "--keyword", KW)
        info = data["tavily"]
        self.assertEqual((info["topic"], info["planned"], info["scan"]["requests"]), ("authors", 3, 3))
        self.assertFalse(any(r["supplement"] for r in info["rounds"]))
        self.assertEqual([data["platforms"], data["directory"]["tools"], info["other"], info["candidates"],
                          info["shortlist"]], [[], [], [], [], []])
        site, = info["matches"]
        self.assertEqual((site["kind"], site["entry"], site["action"]), ("page", "https://bookhub.org/posts/new", "新增文章"))
        self.assertEqual([site[k] for k in ("guide", "archive", "editor_guide")], [guide["url"]] * 3)
        text, _ = self.invoke("--client", "t", *options, "--top", "1000")
        self.assertIn("作品加標籤", text)
        self.assertIn("平台主網域", text)
        self.assertIn("本批符合門檻的文章編輯器入口 1 筆", text)
        self.assertIn("新增文章  " + site["entry"], text)
        self.assertIn(site["step"], text)
        self.assertEqual(text.count(guide["url"]), 1)
        for excluded in ("建頁", "補查", "待核實", "creativehub.org", "artbooks.org", "taghub.org", "queryhub.org"):
            self.assertNotIn(excluded, text + str(info))
        self.assertEqual(request.call_count, 3)
        for req in request.call_args_list:
            self.assertEqual(req.kwargs["json_body"]["search_depth"], "basic")
            self.assertNotIn(KW, str(req.kwargs))
        key.assert_not_called()
        self.key.assert_not_called()
        self.lookup.assert_not_called()

    def test_authors_labels_separate_guides_and_keeps_previous_editors_in_history(self):
        author = dict(author_help(), raw_content="Create a new tag for your own blog post.")
        archive = dict(author, url="https://help.bookhub.org/guide/tag-pages",
                       raw_content="A public tag page is automatically created for each tag on your blog "
                                   "and lists all your published posts.")
        editor = dict(title="Writing your first post", url="https://help.bookhub.org/guide/writing",
                      raw_content="Start your blog post in the editor. [Write a post](https://bookhub.org/posts/new)")
        request = self.stub("serpwatch.host_tavily.request")
        request.side_effect = [({"results": [author, archive, editor]}, {}), ({"results": [tag_help()]}, {})]
        options = ("--tavily", "authors", "--keyless")
        text, _ = self.invoke("--client", "t", *options)
        self.assertIn("本批未達門檻或缺少外鏈資料", text)
        for label, page in (("新增標籤", author), ("公開標籤頁", archive), ("編輯器入口", editor)):
            self.assertIn(f"官方說明（{label}）  " + page["url"], text)
        with patch("serpwatch.host_tavily.recent", return_value=False):
            text, _ = self.invoke("--client", "t", *options)
        current, history = text.split("先前找到的文章編輯器入口")
        self.assertIn("本批未找到", current)
        self.assertNotIn("bookhub.org", current)
        self.assertIn("https://bookhub.org/posts/new", history)
        self.assertTrue(self.result(*options, "--discover")["directory"]["tools"])
        self.assertFalse(self.result(*options)["directory"]["tools"])
        self.assertEqual(request.call_count, 2)
        self.lookup.assert_called_once()

    def test_sitewide_requires_cross_author_evidence_and_separates_read_only_references(self):
        key = self.stub("serpwatch.tavily_grant.key")
        request = self.stub("serpwatch.host_tavily.request")
        guide = sitewide_help()
        request.return_value = ({"results": [guide, author_help("bloghub.org"), catalog_page("artbooks.org")]}, {})
        self.stub("serpwatch.host_reference.lookup").return_value = {
            "updated": NOW.isoformat(), "ranks": {"bookhub.org": {"rank": 101, "subnets": 900}}}
        options = ("--tavily", "sitewide", "--keyless")
        data = self.result(*options, "--rounds", "3", "--top", "100", "--keyword", KW)
        info = data["tavily"]
        self.assertEqual((info["topic"], info["planned"], info["scan"]["requests"]), ("sitewide", 3, 3))
        self.assertFalse(any(r["supplement"] for r in info["rounds"]))
        self.assertEqual([data["platforms"], data["directory"]["tools"], info["other"], info["candidates"],
                          info["shortlist"]], [[], [], [], [], []])
        site, = info["matches"]
        self.assertEqual((site["domain"], site["entry"], site["evidence"]), ("bookhub.org", "", "official_docs"))
        self.assertEqual((site["guide"], site["archive"]), (guide["url"], guide["url"]))
        self.assertNotIn("editor_guide", site)
        self.assertTrue(info["retained"])
        text, _ = self.invoke("--client", "t", *options, "--top", "1000")
        results, retained = text.split("唯讀參考（不計入搜尋結果）")
        self.assertIn("本批符合門檻的全站公開標籤平台 1 筆", results)
        self.assertIn("文件自動辨識 · 僅有官方說明", results)
        self.assertIn(site["step"], results)
        self.assertIn("官方說明（加標籤、跨作者標籤頁）  " + guide["url"], results)
        self.assertEqual(results.count(guide["url"]), 1)
        for ref in info["retained"]:
            for field in ("name", "entry", "guide"):
                self.assertIn(ref[field], retained)
                self.assertNotIn(ref[field], results)
        for excluded in ("建頁", "編輯器入口", "bloghub.org", "artbooks.org", "/posts/new"):
            self.assertNotIn(excluded, text + str(data))
        self.assertEqual(request.call_count, 3)
        for req in request.call_args_list:
            self.assertEqual(req.kwargs["json_body"]["search_depth"], "basic")
            self.assertNotIn(KW, str(req.kwargs))
        key.assert_not_called()
        self.key.assert_not_called()
        self.lookup.assert_not_called()

    def test_sitewide_verified_creator_workspace_stays_separate_from_current_results(self):
        guide = dict(title="Use hashtags on Instagram", url="https://help.instagram.com/351460621611097",
                     raw_content="You can add hashtags to your public posts. See the hashtag page showing all "
                                 "photos and videos people have uploaded with that hashtag.")
        request = self.stub("serpwatch.host_tavily.request")
        request.side_effect = [({"results": [guide]}, {}), ({"results": [author_help()]}, {})]
        options = ("--tavily", "sitewide", "--keyless")
        site, = self.result(*options)["tavily"]["matches"]
        self.assertEqual((site["evidence"], site["guide"]), ("official_match", guide["url"]))
        self.assertTrue(site["entry"])
        with patch("serpwatch.host_tavily.recent", return_value=False):
            text, _ = self.invoke("--client", "t", *options)
        current, history = text.split("先前找到的全站公開標籤平台")
        self.assertIn("本批未找到", current)
        self.assertNotIn(site["entry"], current)
        self.assertIn("官方資料配對", history)
        self.assertIn(f"{site['action']}  {site['entry']}", history)
        self.assertIn(site["step"], history)
        self.assertEqual(history.count(guide["url"]), 1)
        self.assertNotIn("bookhub.org", text)
        full = self.result(*options, "--discover", "--refresh")
        self.assertTrue(full["platforms"])
        self.assertTrue(full["directory"]["tools"])
        self.assertFalse(self.result(*options)["directory"]["tools"])
        self.assertEqual(request.call_count, 2)
        self.search.assert_called_once_with(KW)
        self.lookup.assert_called_once()

    def test_sitewide_failed_first_search_shows_only_read_only_references(self):
        request = self.stub("serpwatch.host_tavily.request")
        request.side_effect = APIError(429, {"error": PRIVATE})
        text, error = self.invoke("--client", "t", "--tavily", "sitewide", "--keyless", code=1)
        self.assertIn("受限", error)
        self.assertIn("尚無全站公開標籤快照", text)
        self.assertIn("唯讀參考（不計入搜尋結果）", text)
        self.assertNotIn("本批符合門檻", text)
        self.assertNotIn("建頁", text)
        request.assert_called_once()

    def test_failed_discovery_keeps_existing_directory(self):
        initial = self.result("--discover")["directory"]
        self.clock.now.return_value += timedelta(minutes=3)
        self.lookup.side_effect = [APIError(429, {"error": PRIVATE}), ({"results": {"bindings": []}}, {})]
        for _ in range(2):
            failed = self.result("--discover", code=1)
            self.assertTrue(failed["errors"])
            self.assertEqual(failed["directory"], initial)
        self.assertEqual(self.result()["directory"], initial)
        self.provider.assert_not_called()

    def test_cache_scope_and_exact_five_minute_expiry(self):
        for cid, term, source, ts in (("t", KW, "demo", NOW), ("other", KW, "serpapi", NOW),
                                      ("t", OTHER, "serpapi", NOW), ("t", KW, "serpapi", NOW + timedelta(days=1))):
            self.store.save_run(cid, term, self.page, source, ts.isoformat())
        fresh = self.result("--keyword", " " + KW + " ", "--refresh")
        self.assertEqual((fresh["snapshots"], fresh["keyword"]), (1, KW))
        self.search.assert_called_once_with(KW)
        self.assertEqual(self.provider.return_value.retries, 1)
        self.clock.now.return_value = NOW + timedelta(minutes=5)
        self.assertEqual(self.result("--refresh")["snapshots"], 1)
        self.search.assert_called_once()
        self.clock.now.return_value += timedelta(seconds=1)
        self.assertEqual(self.result("--refresh")["snapshots"], 2)
        self.assertEqual(self.search.call_args_list, [call(KW), call(KW)])
        self.lookup.assert_not_called()

    def test_all_keywords_once_skip_recent_fetches(self):
        self.client["keywords"] = [KW, KW, "  ", " " + OTHER + " ", OTHER]
        self.cfg.save()
        self.store.save_run("t", KW, self.page, "serpapi", (NOW - timedelta(minutes=1)).isoformat())
        result = self.result("--refresh", "--days", "30")
        self.assertEqual((result["terms"], result["snapshots"]), (2, 2))
        self.assertEqual(set(result["latest_times"]), {KW, OTHER})
        self.search.assert_called_once_with(OTHER)

    def test_discover_failure_does_not_erase_explicit_search_result(self):
        self.lookup.side_effect = APIError(503, {"message": PRIVATE})
        data = self.result("--discover", "--refresh", code=1)
        self.assertEqual(len(data["errors"]), 1)
        self.assertEqual(data["snapshots"], 1)
        self.assertFalse(data["directory"]["tools"])
        self.lookup.assert_called_once()
        self.search.assert_called_once_with(KW)
        self.assertEqual(self.result()["platforms"][0]["latest"], 3)

    def test_invalid_options_stop_before_directory_or_search(self):
        for args, code in (([], 2), (["--client", "missing"], 1), (["--client", "t", "--days", "2"], 2),
                           (["--client", "t", "--keyword", " "], 1), (["--client", "t", "--keyword", ""], 1),
                           (["--client", "t", "--keyword", OTHER], 1)):
            with self.subTest(args=args):
                _, error = self.invoke("--refresh", "--discover", *args, code=code)
                self.assertTrue(error)
                self.lookup.assert_not_called()
                self.key.assert_not_called()
                self.provider.assert_not_called()

    def test_no_terms_and_no_authorization_do_not_start_requests(self):
        self.key.return_value = ""
        result = self.result("--refresh", code=1)
        self.assertIn("SerpAPI", result["errors"][0])
        self.key.return_value = "tvly-" + KEY
        result = self.result("--refresh", code=1)
        self.assertIn("Tavily", result["errors"][0])
        self.client["keywords"] = []
        self.cfg.save()
        result = self.result("--refresh", code=1)
        self.assertIn("關鍵字", result["errors"][0])
        self.assertEqual(self.store.runs("t", KW, 1), [])
        self.provider.assert_not_called()
        self.lookup.assert_not_called()

    def test_upstream_error_or_empty_reply_keeps_old_ranks_and_stops_further_spending(self):
        self.client["keywords"] = [KW, OTHER]
        self.cfg.save()
        self.store.save_run("t", KW, self.page, "serpapi", (NOW - timedelta(hours=5)).isoformat())
        self.search.side_effect = [RuntimeError(f"{PRIVATE} ?api_key={KEY}"), SerpPage([])]
        failed = self.result("--refresh", code=1)
        self.assertTrue(failed["errors"])
        self.assertEqual((failed["snapshots"], failed["platforms"][0]["latest"]), (1, 3))
        _, log = self.invoke("--client", "t", "--refresh", code=1)
        self.assertTrue(log)
        self.assertEqual(self.search.call_args_list, [call(KW), call(KW)])
        self.assertEqual(len(self.store.runs("t", KW, 10)), 1)
        self.assertFalse(self.store.runs("t", OTHER, 1))
        self.assertNotIn(KEY, "\n".join(self.store.conn.iterdump()))

    def test_changed_client_prevents_commit(self):
        def change_config(_):
            self.client["keywords"] = [OTHER]
            self.cfg.save()
            return self.page

        self.search.side_effect = change_config
        failed = self.result("--refresh", code=1)
        self.assertIn("設定", failed["errors"][0])
        self.assertFalse(self.store.runs("t", KW, 1))

    def test_bad_upstream_url_is_redacted_and_save_rolls_back(self):
        self.store.save_run("t", KW, self.page, "serpapi", (NOW - timedelta(hours=1)).isoformat())
        # URL 剖析錯誤可能把整個主機名稱放入例外訊息。
        self.search.return_value = self.serp({2: (f"https://{PRIVATE}：443/", "畸形網址")})
        failed = self.result("--refresh", code=1)
        self.assertTrue(failed["errors"])
        self.assertEqual(failed["snapshots"], 1)
        self.assertEqual(failed["platforms"][0]["latest"], 3)
        self.assertEqual(len(self.store.runs("t", KW, 10)), 1)
