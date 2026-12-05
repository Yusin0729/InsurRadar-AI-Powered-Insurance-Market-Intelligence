"""階段 1 修正的回歸測試：觀察 ID、拒絕清單、證據視窗、索引復原、逾時與錯誤判斷；不呼叫 Gemini。

執行：python -B -m unittest discover -s tests -p test_stage1_regressions.py -v
外部套件：numpy、google-genai（只建立物件，不連線）、httpx（google-genai 附帶）、streamlit AppTest。
"""

import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
import numpy as np
from google import genai
from streamlit.testing.v1 import AppTest

from services import c_retriever, gemini_retry as gr
from services.c_retriever import HybridRetriever
from services.data_service import load_dataset
from services.llm_service import call_gemini_api, prepare_analysis_context, validate_and_sanitize_insights
from services.rag_service import call_gemini_rag_api

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def insight(**changes):
    return {"insight_id": "llm_insight_001", "title": "標題", "statement": "觀察內容",
            "product_ids": ["mock_product_001"], "evidence_ids": ["mock_evidence_001"], **changes}


class InsightSanitizeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = load_dataset()
        cls.rates = prepare_analysis_context(cls.dataset)["rates_lookup"]

    def run_validate(self, items):
        return validate_and_sanitize_insights(json.dumps(items), self.dataset, self.rates)

    def test_duplicate_or_non_string_ids_become_unique(self):
        accepted, rejected = self.run_validate(
            [insight(), insight(), insight(insight_id=7), insight(insight_id=None)])
        self.assertEqual(rejected, [])
        ids = [item["insight_id"] for item in accepted]
        self.assertEqual(len(set(ids)), 4)
        self.assertTrue(all(isinstance(value, str) for value in ids))

    def test_malformed_fields_are_rejected_without_exception(self):
        bad = [
            insight(product_ids=[{"id": 1}], statement="宣告利率 3.1%"),
            insight(product_ids=[["mock_product_001"]]),
            insight(evidence_ids=[{"id": 1}]), insight(evidence_ids=[None]),
            insight(title=None), insight(statement=None), insight(title=3),
        ]
        accepted, rejected = self.run_validate(bad)
        self.assertEqual((accepted, len(rejected)), ([], len(bad)))


class GeminiViewTest(unittest.TestCase):
    def open_page(self, title, analysis):
        app = AppTest.from_file(str(APP_PATH), default_timeout=15).run()
        app.session_state["gemini_dashboard_analysis"] = {
            "dataset_id": load_dataset()["dataset_id"], "model": "m",
            "created_at": "2026-12-01T00:00:00+00:00", "rejected_insights": [], **analysis}
        pages = app._registered_pages
        app._page_hash = next(key for key, page in pages.items() if page["page_name"] == title)
        return app.run()

    def test_dashboard_shows_rejected_items(self):
        app = self.open_page("總覽儀表板", {
            "status": "error", "insights": [], "error_message": "全部遭拒",
            "rejected_insights": [{"raw_item": {"title": "x"}, "reasons": ["原因甲"]}]})
        app.radio(key="dashboard_insight_mode").set_value("gemini").run()
        self.assertEqual([item.message for item in app.exception], [])
        self.assertIn("原因：原因甲", [item.value for item in app.caption])

    def test_dashboard_gemini_insight_dialog_finds_insight(self):
        # Gemini 觀察卡片自第 4 階段起只在總覽儀表板顯示。
        item = insight(title="即時觀察", generation_mode="llm", is_mock=True,
                       conclusion_review_status="unreviewed",
                       conclusion_reviewed_by=None, conclusion_reviewed_at=None)
        app = self.open_page("總覽儀表板", {"status": "success", "insights": [item]})
        app.radio(key="dashboard_insight_mode").set_value("gemini").run()
        app.button(key="evidence_open_gemini_insight_llm_insight_001").click().run()
        self.assertEqual([entry.message for entry in app.exception], [])
        self.assertNotIn("對應的觀察已不存在", " ".join(entry.value for entry in app.error))
        texts = [entry.value for entry in app.markdown]
        self.assertIn("即時觀察", texts)                # 視窗內的觀察標題
        self.assertNotIn("AI 結論複核：不適用（此處檢視來源資料）", texts)


class IndexRecoveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = load_dataset()

    def setUp(self):
        self.calls = []
        self.fail = False
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def embedder(self, model=None, size=64):
        def embed(texts, task_type):
            self.calls.append(task_type)
            if self.fail:
                raise RuntimeError("503 UNAVAILABLE")
            rows = np.zeros((len(texts), size), dtype=np.float32)
            for row, text in zip(rows, texts):
                for ch in text:
                    row[ord(ch) % size] += 1
            return rows.tolist()
        if model:
            embed.model = model
        return embed

    def make(self, **kwargs):
        return HybridRetriever(self.dataset, embedder=self.embedder(**kwargs), index_dir=self.folder, min_score=0.0)

    def test_index_failure_recovers_after_cooldown(self):
        retriever = self.make()
        self.fail = True
        retriever.search("宣告利率")
        self.assertEqual(retriever.last_mode, "keyword")
        self.fail = False
        retriever.search("宣告利率")              # 冷卻中：不再呼叫嵌入
        self.assertEqual(len(self.calls), 1)
        retriever._next_index_try = time.monotonic() - 1
        retriever.search("宣告利率")
        self.assertEqual(retriever.last_mode, "hybrid")

    def test_corrupted_cache_is_rebuilt(self):
        first = self.make()
        first.build_index()
        path = first._cache_path()
        for broken in (b"not a zip", b"", path.read_bytes()[:-200]):
            with self.subTest(size=len(broken)):
                path.write_bytes(broken)
                second = self.make()
                second.search("宣告利率")
                self.assertEqual(second.last_mode, "hybrid")
                self.assertIsNotNone(second._read_cached_matrix(path))
        self.assertEqual(list(self.folder.glob("*.tmp")), [])

    def test_cache_is_separated_by_model_and_keeps_default_name(self):
        default = self.make(model=c_retriever.DEFAULT_EMBED_MODEL)
        self.assertEqual(default._cache_path(), self.make()._cache_path())
        self.assertNotIn("gemini", default._cache_path().name)
        self.assertNotEqual(self.make(model="models/other")._cache_path(), default._cache_path())
        self.assertEqual(self.make(model="models/other")._cache_path().parent, self.folder)

    def test_dimension_mismatch_falls_back_to_keyword(self):
        self.make().build_index()
        retriever = self.make(size=32)
        self.assertTrue(retriever.search("宣告利率"))
        self.assertEqual(retriever.last_mode, "keyword")
        self.assertIn("維度", retriever.last_error)

    def test_unwritable_cache_still_searches_but_build_tool_reports(self):
        with patch("services.c_retriever._write_matrix", side_effect=OSError("唯讀")):
            retriever = self.make()
            retriever.search("宣告利率")
            self.assertEqual(retriever.last_mode, "hybrid")
            with self.assertRaisesRegex(RuntimeError, "唯讀"):
                self.make().build_index()


class TimeoutAndErrorTest(unittest.TestCase):
    def test_numbers_in_messages_are_not_status_codes(self):
        for text in ("limit is 1500 tokens", "500 tokens over limit", "INTERNAL_NAME invalid", "row 429"):
            self.assertFalse(gr.is_transient(ValueError(text)), text)
        for text in ("503 UNAVAILABLE. {}", "HTTP 503", "{'error': {'code': 429}}", "model overloaded",
                     "Gemini API 呼叫過程中發生錯誤：503 UNAVAILABLE"):
            self.assertTrue(gr.is_transient(RuntimeError(text)), text)

    def test_status_code_takes_priority_over_message(self):
        response = {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "HTTP 503 in text"}}
        self.assertFalse(gr.is_transient(genai.errors.ClientError(400, response)))
        response = {"error": {"code": 503, "status": "UNAVAILABLE", "message": "busy"}}
        self.assertTrue(gr.is_transient(genai.errors.ServerError(503, response)))

    def test_timeout_is_friendly_and_not_retried_past_budget(self):
        timeout = httpx.ReadTimeout("The read operation timed out")
        self.assertTrue(gr.is_transient(timeout))
        self.assertTrue(gr.is_transient(TimeoutError()))
        self.assertEqual(gr.friendly_message(timeout, "失敗："), gr.BUSY_MESSAGE)
        calls = []

        def slow():
            calls.append(1)
            raise timeout
        with patch("services.gemini_retry.time.monotonic", side_effect=[0.0, gr.RETRY_BUDGET]):
            with self.assertRaises(httpx.ReadTimeout):
                gr.with_retry(slow, sleep=lambda _: None)
        self.assertEqual(len(calls), 1)

    def test_clients_are_created_with_timeout(self):
        for call, seconds in ((call_gemini_rag_api, gr.RAG_TIMEOUT), (call_gemini_api, gr.ANALYSIS_TIMEOUT)):
            with patch("google.genai.Client") as client:
                client.return_value.models.generate_content.return_value.text = "{}"
                call("p", api_key="k", model="m")
                self.assertEqual(client.call_args.kwargs["http_options"].timeout, seconds * 1000)

    def test_embedding_uses_short_timeout_for_questions(self):
        with patch("google.genai.Client") as client:
            embed_content = client.return_value.models.embed_content
            embed_content.return_value.embeddings = [type("E", (), {"values": [1.0]})()]
            embed = c_retriever.gemini_embedder("k", "some-model")
            self.assertEqual(embed.model, "some-model")
            for task, seconds in (("RETRIEVAL_QUERY", gr.EMBED_QUERY_TIMEOUT),
                                  ("RETRIEVAL_DOCUMENT", gr.EMBED_DOCUMENT_TIMEOUT)):
                embed(["問題"], task)
                config = embed_content.call_args.kwargs["config"]
                self.assertEqual((config.task_type, config.http_options.timeout), (task, seconds * 1000))


if __name__ == "__main__":
    unittest.main()
