"""模擬 Meta 已授權帳號、發文及回執。所有 API 呼叫和等待均由測試替代。"""
import unittest
from unittest.mock import patch

from serpwatch import direct_meta as meta
from serpwatch.direct_http import APIError

TOKEN = "mock-secret-only"
PAGE_TOKEN = "mock-page-secret"
PAGE = {"id":"44", "name":"編輯部", "category":"Publisher", "can_post":True, "is_published":True}
MANAGED = {"id":"44", "access_token":PAGE_TOKEN, "tasks":["PROFILE_PLUS_CREATE_CONTENT"]}
USER_ERROR = APIError(400, {"error":{"code":100}})
SCOPES = {"data":[{"permission":scope, "status":"granted"} for scope in (
    "pages_manage_posts", "pages_show_list", "pages_read_engagement")]}
FB = {"token":PAGE_TOKEN, "subject":"44", "target":"44", "identity":"編輯部"}
USER = {"token":TOKEN, "subject":"55", "target":"55", "identity":"@owner"}
THREADS = {"id":"55", "username":"owner"}
INSTAGRAM = {"user_id":"55", "id":"999", "username":"owner", "account_type":"MEDIA_CREATOR"}
QUOTA = {"data":[{"quota_usage":2, "config":{"quota_total":50}}]}
POST = {"operation":"create", "title":"標題", "content":"內容"}
IMAGE = dict(POST, media_url="https://images.example/圖片.JPEG?size=1080")
FB_URL = "https://www.facebook.com/team/posts/77"
IG_URL = "https://www.instagram.com/p/ABC_7/"
TH_URL = "https://www.threads.com/@owner/post/ABC_7"


class MetaTests(unittest.TestCase):
    def setUp(self):
        send = patch.object(meta, "request")
        self.request = send.start()
        self.addCleanup(send.stop)
        pause = patch.object(meta.time, "sleep")
        self.sleep = pause.start()
        self.addCleanup(pause.stop)

    def replies(self, *responses):
        self.request.reset_mock()
        self.request.side_effect = [r if isinstance(r, Exception) else (r, {}) for r in responses]

    def posts(self):
        return [call for call in self.request.call_args_list if call.args[0] == "POST"]

    def test_facebook_user_grant_uses_page_token_and_checks_every_permission(self):
        self.replies(USER_ERROR, SCOPES, {"data":[MANAGED]}, PAGE)
        self.assertEqual(meta.identify("facebook", TOKEN), FB)
        self.assertEqual(self.request.call_args.kwargs["token"], PAGE_TOKEN)
        self.assertTrue(self.request.call_args_list[2].args[1].endswith("/me/accounts"))
        for scopes in ({"data":[]}, {"data":SCOPES["data"][:-1]}):
            self.replies(USER_ERROR, scopes)
            with self.assertRaises(ValueError):
                meta.identify("facebook", TOKEN)
        self.replies(USER_ERROR, SCOPES, {"data":[dict(MANAGED, tasks=["ANALYZE"])]})
        with self.assertRaisesRegex(ValueError, "建立內容"):
            meta.identify("facebook", TOKEN)
        self.assertFalse(self.posts())

    def test_multiple_pages_require_explicit_id_and_paging_never_follows_arbitrary_url(self):
        other = dict(MANAGED, id="88")
        first = {"data":[other], "paging":{"next":"https://other.example/?secret=bad", "cursors":{"after":"next"}}}
        for listing in ({"data":[MANAGED, other]}, first):
            self.replies(USER_ERROR, SCOPES, listing)
            with self.assertRaisesRegex(ValueError, "Page ID"):
                meta.identify("facebook", TOKEN)
        self.replies(USER_ERROR, SCOPES, first, {"data":[MANAGED]}, PAGE)
        self.assertEqual(meta.identify("facebook", TOKEN, "44"), FB)
        self.assertTrue(all(c.args[1].startswith("https://graph.facebook.com/") for c in self.request.call_args_list))
        self.assertEqual(self.request.call_args_list[-2].kwargs["params"]["after"], "next")
        self.replies(USER_ERROR, SCOPES, {"data":[other]})
        with self.assertRaises(ValueError):
            meta.identify("facebook", TOKEN, "44")
        self.replies(USER_ERROR, SCOPES, {"data":[MANAGED]}, dict(PAGE, id="88"))
        with self.assertRaises(ValueError):
            meta.identify("facebook", TOKEN, "44")

    def test_page_token_has_to_belong_to_a_public_writable_page(self):
        self.replies(PAGE)
        self.assertEqual(meta.identify("facebook", PAGE_TOKEN), {k:v for k,v in FB.items() if k != "token"})
        for changes in ({"category":""}, {"is_published":False}, {"can_post":False}, {"id":"44/other"}):
            self.replies(dict(PAGE, **changes))
            with self.assertRaises(ValueError):
                meta.identify("facebook", PAGE_TOKEN)
        self.replies(PAGE)
        with self.assertRaises(ValueError):
            meta.identify("facebook", PAGE_TOKEN, "88")

    def test_professional_identity_and_read_only_quota_check(self):
        for platform, profile, edge in (("instagram", INSTAGRAM, "content_publishing_limit"),
                                        ("threads", THREADS, "threads_publishing_limit")):
            self.replies(profile, QUOTA)
            grant = meta.identify(platform, TOKEN)
            self.assertEqual(dict(grant, token=TOKEN), USER)
            self.assertTrue(self.request.call_args.args[1].endswith("/55/" + edge))
            self.replies(profile, {"data":[{"quota_usage":10, "config":{"quota_total":10}}]})
            with self.assertRaisesRegex(ValueError, "額度"):
                meta.identify(platform, TOKEN)
            self.replies(profile, APIError(403, {"error":{"message":TOKEN}}))
            with self.assertRaises(ValueError) as caught:
                meta.identify(platform, TOKEN)
            self.assertNotIn(TOKEN, str(caught.exception))
            self.assertFalse(self.posts())
        self.replies(dict(INSTAGRAM, account_type="PERSONAL"))
        with self.assertRaisesRegex(ValueError, "專業帳號"):
            meta.identify("instagram", TOKEN)

    def test_instagram_login_accepts_single_data_record_only(self):
        self.replies({"data":[dict(INSTAGRAM, account_type="Business")]}, QUOTA)
        self.assertEqual(meta.identify("instagram", TOKEN)["subject"], "55")
        self.replies({"data":[INSTAGRAM, dict(INSTAGRAM, user_id="56")]})
        with self.assertRaises(ValueError):
            meta.identify("instagram", TOKEN)

    def test_reverify_identity_before_any_write_and_keep_secrets_out_of_errors(self):
        for platform, grant, payload, reply in (
            ("facebook", FB, POST, dict(PAGE, id="88")), ("threads", USER, POST, dict(THREADS, id="99")),
            ("instagram", USER, IMAGE, dict(INSTAGRAM, user_id="99")),
        ):
            self.replies(reply)
            self.assertEqual(meta.publish(platform, grant, payload)[0], "failed")
            self.assertFalse(self.posts())
        self.replies(THREADS, QUOTA)
        self.assertEqual(meta.publish("threads", dict(USER, subject="99"), POST)[0], "failed")
        self.assertFalse(self.posts())
        self.replies(APIError(401, {"error":{"message":PAGE_TOKEN}}))
        result = meta.publish("facebook", FB, POST)
        self.assertEqual(result[0], "failed")
        self.assertNotIn(PAGE_TOKEN, repr(result))
        self.assertFalse(self.posts())

    def test_facebook_uses_the_returned_post_permalink(self):
        self.replies(PAGE, {"id":"44_77"}, {"id":"44_77", "is_published":True, "permalink_url":FB_URL + "?ref=test"})
        self.assertEqual(meta.publish("facebook", FB, POST)[:2], ("published", FB_URL))
        post, = self.posts()
        self.assertTrue(post.args[1].endswith("/44/feed"))
        self.assertEqual(post.kwargs["form"], {"message":"標題\n\n內容", "published":"true"})
        self.assertEqual(post.kwargs["token"], PAGE_TOKEN)
        self.assertTrue(self.request.call_args.args[1].endswith("/44_77"))

    def test_ig_and_threads_create_container_wait_then_publish_once_and_read_permalink(self):
        for platform, profile, payload, field, path, url in (
            ("instagram", INSTAGRAM, IMAGE, "status_code", "/55/media", IG_URL),
            ("threads", THREADS, POST, "status", "/55/threads", TH_URL),
        ):
            self.sleep.reset_mock()
            self.replies(profile, QUOTA, {"id":"66"}, {field:"IN_PROGRESS"}, {field:"FINISHED"},
                         {"id":"77"}, {"id":"77", "username":"owner", "permalink":url})
            self.assertEqual(meta.publish(platform, USER, payload)[:2], ("published", url))
            self.sleep.assert_called_once_with(60)
            create, publish = self.posts()
            self.assertTrue(create.args[1].endswith(path))
            self.assertTrue(publish.args[1].endswith(path + "_publish"))
            expected = ({"image_url":IMAGE["media_url"], "caption":"標題\n\n內容"} if platform == "instagram"
                        else {"media_type":"TEXT", "text":"標題\n\n內容"})
            self.assertEqual(create.kwargs["form"], expected)
            self.assertEqual(publish.kwargs["form"], {"creation_id":"66"})
            self.assertTrue(self.request.call_args.args[1].endswith("/77"))
            for call in self.request.call_args_list:
                self.assertEqual(call.kwargs["token"], TOKEN)
                self.assertNotIn(TOKEN, call.args[1])
                self.assertNotIn("access_token", call.kwargs.get("params", {}))

    def test_invalid_input_never_reaches_a_platform(self):
        for url in (None, "", "https://localhost/a.jpg", "http://images.example/a.jpg",
                    "https://192.168.0.1/a.jpeg", "https://[::1]/a.jpg", "https://a:b@example.com/a.jpg",
                    "https://img.example/a.png?x=.jpg", "https://img.example/a.jpg#fragment"):
            self.assertEqual(meta.publish("instagram", USER, dict(POST, media_url=url))[0], "failed")
        for platform, payload in (("threads", dict(POST, content="字"*500)),
                                  ("instagram", dict(IMAGE, content="字"*2200)),
                                  ("facebook", dict(POST, operation="update")), ("threads", IMAGE)):
            self.assertEqual(meta.publish(platform, USER, payload)[0], "failed")
        for token, target in (("a\nb", ""), ("", ""), (TOKEN, "../55")):
            with self.assertRaises(ValueError):
                meta.identify("instagram", token, target)
        self.request.assert_not_called()

    def test_failed_or_unconfirmed_containers_never_trigger_a_publish_request(self):
        for status, expected in (("EXPIRED", "failed"), ("ERROR", "failed"), ("PUBLISHED", "pending"),
                                 ("IN_PROGRESS", "failed"), ("UNKNOWN", "pending")):
            self.replies(THREADS, QUOTA, {"id":"66"}, *[{"status":status}]*3)
            self.assertEqual(meta.publish("threads", USER, POST)[0], expected)
            self.assertEqual(len(self.posts()), 1)
        self.replies(INSTAGRAM, QUOTA, {"id":"../../bar"})
        self.assertEqual(meta.publish("instagram", USER, IMAGE)[0], "pending")
        self.assertEqual(len(self.posts()), 1)

    def test_unknown_delivery_or_invalid_receipt_never_retries(self):
        for reply in (APIError(), APIError(502), APIError(408), APIError(400, {"error":{"is_transient":True}}),
                      {}, {"id":"88_77"}, {"error":{"message":TOKEN}}):
            self.replies(PAGE, reply)
            self.assertEqual(meta.publish("facebook", FB, POST)[:2], ("pending", ""))
            self.assertEqual(len(self.posts()), 1)
        receipt = {"id":"44_77", "is_published":True, "permalink_url":FB_URL}
        for reply in (APIError(403), dict(receipt, id="44_78"), dict(receipt, is_published=False),
                      dict(receipt, permalink_url="https://www.facebook.com/88/posts/77"),
                      dict(receipt, permalink_url="https://www.facebook.com/44/posts/99"),
                      dict(receipt, permalink_url="https://other.example/user/posts/77")):
            self.replies(PAGE, {"id":"44_77"}, reply)
            self.assertEqual(meta.publish("facebook", FB, POST)[:2], ("pending", ""))
            self.assertEqual(len(self.posts()), 1)
        self.replies(THREADS, QUOTA, {"id":"66"}, {"status":"FINISHED"}, {"id":"77"},
                     {"id":"77", "username":"owner", "permalink":TH_URL.replace("owner","stranger")})
        self.assertEqual(meta.publish("threads", USER, POST)[:2], ("pending", ""))
        self.assertEqual(len(self.posts()), 2)
