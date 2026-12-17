"""本機報告只讀取暫存資料庫內的快照，分開計算待抓取的關鍵字。"""
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from serpwatch import __main__ as cli
from serpwatch.cases import Cases
from serpwatch.report import generate_reports
from test_core import Base, DAY1, KW, NEG


class ClientReportTests(Base):
    def test_selected_client_updates_global_index_without_replacing_other_report(self):
        self.save(self.serp({2: NEG}), DAY1)
        self.client["keywords"] = [KW, " 新詞 ", "新詞", " "]
        self.client["paused_keywords"] = ["暫停詞"]
        self.cfg.clients.append({**self.client, "id": "b", "name": "品牌 <B>", "keywords": ["品牌 B"]})
        self.store.save_run("b", "品牌 B", self.serp(), "test", DAY1)
        cases = Cases(self.store)
        cases.sync(self.store, self.cfg)
        case = cases.list("t")[0]
        out = self.tmp / "reports"
        out.mkdir()
        other = out / "b.html"
        other.write_text("保持原樣", encoding="utf-8")
        target = generate_reports(self.cfg, self.store, "t")
        self.assertEqual(target, out / "t.html")
        self.assertEqual(other.read_text(encoding="utf-8"), "保持原樣")
        page = target.read_text(encoding="utf-8")
        self.assertIn(f'/case/{case["id"]}', page)
        self.assertIn("1 個關鍵字待首次抓取", page)
        index = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn(f"{KW} · 1 個關鍵字", index)
        self.assertIn("品牌 &lt;B&gt;", index)
        self.assertEqual(index.count('data-label="關鍵字"'), 2)

    def test_cli_summarizes_many_pending_keywords_without_fetching(self):
        self.client["keywords"] = [f"關鍵字{i}" for i in range(1000)]
        self.cfg.save()
        with patch.object(cli, "SerpApiProvider") as provider, redirect_stdout(StringIO()) as log:
            cli.main(["--config", str(self.cfg_path), "report"])
        provider.assert_not_called()
        out = self.tmp / "reports"
        self.assertIn(str(out / "index.html"), log.getvalue())
        index = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn(f"{KW} · 1000 個關鍵字", index)
        self.assertNotIn("關鍵字999", index)
        self.assertNotIn("<table", index)
        self.assertIn("1000 個關鍵字待首次抓取", (out / "t.html").read_text(encoding="utf-8"))

    def test_all_paused_keywords_are_neither_pending_nor_ranked(self):
        self.save(self.serp({2: NEG}), DAY1)
        self.client.update(keywords=[], paused_keywords=[KW])
        index = generate_reports(self.cfg, self.store)
        for path in (index, index.parent / "t.html"):
            html = path.read_text(encoding="utf-8")
            self.assertIn("目前沒有監控中的關鍵字", html)
            self.assertNotIn("待首次抓取", html)
            self.assertNotIn(NEG[1], html)
