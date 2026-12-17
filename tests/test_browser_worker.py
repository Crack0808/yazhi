"""在獨立臨時目錄內以模擬 Playwright 跑 Python → Node 管道，不連外或啟動 Chrome。"""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from serpwatch import media_browser

FAKE_BROWSER = """
const events = require("node:events");
class Page extends events.EventEmitter {
  constructor(ctx) { super(); this.ctx = ctx; this.href = 'about:blank'; }
  context() { return this.ctx; }
  url() { return this.href; }
  async goto(url) { this.href = url; }
}
class Browser extends events.EventEmitter {
  constructor() { super(); this.tabs = [new Page(this)]; }
  async newPage() { const p = new Page(this); this.tabs.push(p); return p; }
  pages() { return [...this.tabs]; }
  async close() { this.tabs = []; }
}
exports.chromium = {launchPersistentContext: async (profile, options) => {
  const browser = new Browser();
  browser.headless = options.headless;
  return browser;
}};
"""

FAKE_ADAPTER = """
exports.identify = async (page, job) => page.context().headless ? job.identity : '';
exports.publish = async (page, job, report) => {
  if (job.headline === '有標籤' && job.tag !== '攝影') throw Error('missing tag');
  if (!page.context().headless || job.operation !== 'create' || job.content !== '本機測試內容')
    throw Error('unexpected dispatch');
  process.stdout.write(JSON.stringify({ready:true}) + '\\n');
  report('正在核對發布結果');
  return {state:'published', url:job.platform === 'vocus'
    ? 'https://vocus.cc/article/6b0698b1fd8978000197ff49' : job.platform === 'github'
    ? 'https://gist.github.com/owner/abcdabcdabcdabcdabcdabcdabcdabcd' : job.identity + '/posts/123'};
};
"""


@unittest.skipUnless(shutil.which("node"), "瀏覽器元件需 Node.js")
class WorkerIntegration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        browser = self.root / "browser"
        shutil.copytree(media_browser.WORKER.parent, browser)
        for adapter in ("vocus.cjs", "blogs.cjs", "gist.cjs"):
            (browser / adapter).write_text(FAKE_ADAPTER, encoding="utf-8")
        fake = self.root / "node_modules" / "playwright-core"
        fake.mkdir(parents=True)
        (fake / "index.js").write_text(FAKE_BROWSER)
        worker = patch.object(media_browser, "WORKER", browser / "worker.cjs")
        worker.start()
        self.addCleanup(worker.stop)
        self.account = dict(profile="1" * 32, platform="104", alias="企業", identity="", manual=0,
                            mode="browser", salon="", category="")
        self.events = []

    def notify(self, value):
        if isinstance(value, media_browser.Session):
            value.finish()
        self.events.append(value)

    def test_manual_confirmation_only_during_login(self):
        root = self.root / "profiles"
        result = media_browser.run(root, self.account, progress=self.notify)
        self.assertEqual((result["state"], result["confirmed"]), ("manual", True))
        self.assertTrue((root / self.account["profile"]).is_dir())
        self.account["manual"] = 1
        article = dict(operation="create", title="標題", content="本機測試內容")
        with self.assertRaises(ValueError):
            media_browser.run(root, self.account, article, self.notify)
        self.assertIn(media_browser.BROWSER_PLATFORMS["104"]["login_hint"], self.events[0])
        self.assertEqual(len([e for e in self.events if isinstance(e, media_browser.Session)]), 1)

    def test_background_publish_has_no_interactive_session(self):
        root = self.root / "profiles"
        for platform, identity in (("vocus", "https://vocus.cc/user/owner"),
                                   ("pixnet", "https://owner.pixnet.net/blog"),
                                   ("github", "https://github.com/owner")):
            with self.subTest(platform=platform):
                account = dict(self.account, platform=platform, identity=identity, state="connected", salon="沙龍")
                article = dict(operation="create", title="標題", content="本機測試內容")
                result = media_browser.run(root, account, article, self.notify)
                self.assertEqual(result["state"], "published")
                self.assertNotIn("confirmed", result)
        self.assertEqual(self.events.count("正在核對發布結果"), 3)
        self.assertTrue(all(isinstance(e, str) for e in self.events))

    def test_vocus_tag_forwarded_as_field(self):
        account = dict(self.account, platform="vocus", identity="https://vocus.cc/user/owner",
                       state="connected", salon="我的沙龍")
        article = dict(operation="create", title="有標籤", content="本機測試內容", tag="攝影")
        self.assertEqual(media_browser.run(self.root, account, article)["state"], "published")
        with self.assertRaises(ValueError):
            media_browser.run(self.root, account, dict(article, tag="攝影#另"))

    def test_unsupported_publish_never_dispatches(self):
        account = dict(self.account, platform="pixnet", identity="https://owner.pixnet.net/blog", state="connected")
        article = dict(operation="create", title="標題", content="本機測試內容")
        with patch("serpwatch.media_browser.subprocess.Popen") as launch:
            for changes in (dict(manual=1), dict(state="disabled"), dict(identity=""),
                            dict(platform="medium", identity="https://medium.com/@writer")):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    media_browser.run(self.root, dict(account, **changes), article)
            for changes in (dict(operation="update"), dict(operation=""), dict(target_url=account["identity"]),
                            dict(platform="vocus"), dict(content="")):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    media_browser.run(self.root, account, dict(article, **changes))
            launch.assert_not_called()

    def test_missing_or_wrong_target_rejected_before_dispatch(self):
        with self.assertRaises(ValueError):
            media_browser.run(self.root / "profiles", self.account, dict(operation="update", title="測試",
                             content="本機測試內容", target_url="https://x.com/someone/status/123"))

