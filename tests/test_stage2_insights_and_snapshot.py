"""階段 2：AI 觀察核對規則、送出證據範圍、快照快取與報告指紋；不連網。

執行：python -B -m unittest discover -s tests -p "test_stage2_*.py" -v
外部套件：google-genai（只建立設定物件，不連線）、streamlit AppTest。
"""

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import warnings

import streamlit as st
from streamlit.testing.v1 import AppTest

from services import data_service
from services.data_service import load_dataset
from services.llm_service import (
    MAX_PDF_PARAGRAPHS, call_gemini_api, load_analysis_prompt, prepare_analysis_context, run_ai_analysis,
    validate_and_sanitize_insights,
)
from services.report_service import report_fingerprint, snapshot_digest

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def mock_dataset():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_dataset()


def insight_data():
    """在 Mock 快照上加一筆前月利率，供月份核對。"""
    data = mock_dataset()
    previous = deepcopy(data["rates"][2])
    previous.update(rate_id="mock_rate_prev", period_month="2026-09", rate_percent=3.2, evidence_ids=["mock_evidence_009"])
    data["rates"].append(previous)
    return data


class InsightRuleTests(unittest.TestCase):
    def setUp(self):
        self.data = insight_data()
        self.rates = prepare_analysis_context(self.data)["rates_lookup"]

    def run_one(self, statement, pids=("mock_product_003",), eids=("mock_evidence_009",), **extra):
        item = {"title": "觀察", "statement": statement, "product_ids": list(pids), "evidence_ids": list(eids), **extra}
        accepted, rejected = validate_and_sanitize_insights(json.dumps([item]), self.data, self.rates)
        return accepted, [reason for row in rejected for reason in row["reasons"]]

    def check(self, ok, statement, **kwargs):
        with self.subTest(statement=statement):
            accepted, reasons = self.run_one(statement, **kwargs)
            self.assertEqual(bool(accepted), ok, reasons)

    def test_rate_is_checked_by_month(self):
        self.check(True, "模擬乙宣告利率為 3.30%。")
        self.check(False, "模擬乙宣告利率為 3.20%。")           # 前月的值，沒寫月份以最新月核對
        self.check(True, "2026 年 9 月模擬乙宣告利率為 3.2%。")
        self.check(False, "2026 年 9 月模擬乙宣告利率為 3.3%。")
        self.check(True, "模擬乙宣告利率自 2026 年 10 月由 3.20% 調升至 3.30%，升幅 0.10%。")
        self.check(False, "模擬乙利率 9.99%。")                  # 不需出現「達」「宣告利率」字樣也要核對

    def test_rate_is_checked_by_product(self):
        pids, eids = ("mock_product_003", "mock_product_004"), ("mock_evidence_009", "mock_evidence_010")
        self.check(True, "模擬乙宣告利率 3.30%、模擬丙 3.00%。", pids=pids, eids=eids)
        self.check(False, "模擬乙宣告利率 3.00%、模擬丙 3.30%。", pids=pids, eids=eids)

    def test_difference_is_calculated(self):
        pids, eids = ("mock_product_003", "mock_product_004"), ("mock_evidence_009", "mock_evidence_010")
        for text in ("兩者宣告利率相差 0.30%。", "模擬乙宣告利率較模擬丙高出 30 個基點。", "宣告利率利差達 0.3 個百分點。"):
            self.check(True, text, pids=pids, eids=eids)
        self.check(False, "兩者宣告利率相差 0.15%。", pids=pids, eids=eids)

    def test_evidence_must_relate_to_product(self):
        accepted, reasons = self.run_one("模擬乙宣告利率 3.30%。", eids=("mock_evidence_010",))
        self.assertEqual(accepted, [])
        self.assertIn("沒有關聯", reasons[0])
        self.check(True, "資料日期待確認。", eids=("mock_evidence_016",))  # 無商品關聯的證據不受限

    def test_wording_numbers_and_note(self):
        self.check(False, "模擬乙是最好的選擇。")
        self.check(False, "模擬乙投保年齡 0 至 90 歲。")
        self.check(True, "模擬乙投保年齡 0 至 70 歲。")
        self.check(False, "模擬乙宣告利率 3.30% 為保證利率。")
        accepted, _ = self.run_one("模擬乙宣告利率為 3.30%。")
        self.assertEqual(accepted[0]["statement"], "模擬乙宣告利率為 3.30%（非保證，可能調整）。")
        accepted, _ = self.run_one("見引用證據。", title="模擬乙宣告利率 3.30%")
        self.assertIn("非保證", accepted[0]["statement"])

    def test_pipeline_rejects_unsent_evidence(self):
        item = {"title": "t", "statement": "待補", "product_ids": ["mock_product_006"], "evidence_ids": ["mock_evidence_012"]}
        result = run_ai_analysis(self.data, mock_response=json.dumps([item]))  # 012 沒有原文，不會送出
        self.assertEqual(result["status"], "error")
        self.assertIn("未送給模型", result["rejected_insights"][0]["reasons"][0])


class ContextTests(unittest.TestCase):
    def test_context_matches_allowed_ids_and_limits_pdf_paragraphs(self):
        data = mock_dataset()
        template = next(e for e in data["evidence"] if e["evidence_id"] == "mock_evidence_003")
        for index in range(20):
            data["evidence"].append({**template, "evidence_id": f"doc_x_p001_{index:03d}", "excerpt": f"宣告利率說明 {index}"})
        context = prepare_analysis_context(data)
        sent = [line.split("]")[0][3:] for line in context["evidence_context"].splitlines()]
        self.assertEqual(sorted(sent), context["valid_evidence_ids"])
        self.assertEqual(sum(eid.startswith("doc_x") for eid in sent), MAX_PDF_PARAGRAPHS)
        self.assertNotIn("mock_evidence_012", sent)
        scoped = prepare_analysis_context(data, product_ids=["mock_product_001"])
        self.assertEqual(scoped["valid_product_ids"], ["mock_product_001"])
        self.assertNotIn("mock_evidence_003", scoped["valid_evidence_ids"])

    def test_location_and_rate_heading(self):
        data = insight_data()
        data["evidence"][0].update(page=2, section="測試章節")
        context = prepare_analysis_context(data)
        line = next(line for line in context["evidence_context"].splitlines() if "mock_evidence_001]" in line)
        self.assertIn("頁碼:2", line)
        self.assertIn("章節:測試章節", line)
        self.assertIn("2026-10（最新月）", context["rates_context"])
        self.assertNotIn("2026-09（最新月）", context["rates_context"])
        prompt = load_analysis_prompt()
        self.assertNotIn("當月宣告利率", prompt)
        for text in ("非保證，可能調整", "報酬率", "最新月"):
            self.assertIn(text, prompt)

    def test_structured_output_schema(self):
        client = MagicMock()
        client.models.generate_content.return_value.text = "[]"
        call_gemini_api("p", api_key="k", client=client)
        schema = client.models.generate_content.call_args.kwargs["config"].response_schema
        self.assertEqual(set(schema.__args__[0].model_fields), {"title", "statement", "product_ids", "evidence_ids"})


class SnapshotCacheTests(unittest.TestCase):
    def setUp(self):
        st.cache_data.clear()  # 各測試獨立計算驗證次數
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "dataset.json"
        self.data = json.loads(data_service.DEFAULT_DATASET_PATH.read_text(encoding="utf-8"))
        self.write()
        env = patch.dict(os.environ, {"INSURRADAR_DATASET_PATH": str(self.path)})
        env.start()
        self.addCleanup(env.stop)
        real = data_service.validate_dataset
        counter = patch("services.data_service.validate_dataset", side_effect=real)
        self.validate = counter.start()
        self.addCleanup(counter.stop)

    def write(self):
        self.path.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")

    def open(self):
        app = AppTest.from_file(str(APP_PATH), default_timeout=20).run()
        self.assertEqual([item.message for item in app.exception], [])
        return app

    def captions(self, app):
        return "\n".join(item.value for item in app.caption)

    def test_unchanged_file_is_validated_once_across_reruns_and_sessions(self):
        app = self.open()
        app.run()
        other = self.open()
        self.assertEqual(self.validate.call_count, 1)
        self.assertTrue(any("待補提示" in item.label for item in other.expander))  # 提示保留

    def test_changed_file_is_reloaded(self):
        app = self.open()
        self.data["dataset_id"] = "mock_changed_by_test"
        self.write()
        app.run()
        self.assertIn("mock_changed_by_test", self.captions(app))
        self.assertEqual(self.validate.call_count, 2)

    def test_error_stops_without_fallback_and_is_not_cached(self):
        app = self.open()
        good = self.path.read_text(encoding="utf-8")
        self.path.write_text("{bad", encoding="utf-8")
        app.run()
        self.assertIn("資料快照無法載入", "\n".join(item.value for item in app.error))
        self.assertEqual(len(app.dataframe), 0)
        self.path.write_text(good, encoding="utf-8")
        app.run()
        self.assertEqual(len(app.error), 0)
        self.path.unlink()
        app.run()
        self.assertIn("資料快照無法載入", "\n".join(item.value for item in app.error))

    def test_sessions_do_not_share_objects(self):
        first, second = self.open(), self.open()
        a = first.session_state["_loaded_snapshot"][0]
        a["products"].clear()
        self.assertTrue(second.session_state["_loaded_snapshot"][0]["products"])
        second.run()
        self.assertTrue(second.session_state["_loaded_snapshot"][0]["products"])

    def test_dialog_reuses_validation_report(self):
        app = self.open()
        with patch("ui.snapshot.validate_dataset", side_effect=data_service.validate_dataset) as check:
            button = next(item for item in app.button if item.key and item.key.startswith("evidence_open_"))
            for _ in range(2):
                app.button(key=button.key).click().run()
                self.assertEqual([item.message for item in app.exception], [])
                app.run()
            self.assertEqual(check.call_count, 1)

    def test_report_uses_cached_digest_and_invalidates_on_change(self):
        app = self.open()
        with patch("services.report_service.snapshot_digest", side_effect=AssertionError("不應重新序列化快照")):
            app.run()
            self.assertEqual([item.message for item in app.exception], [])
        app.button(key="report_prepare").click().run()
        self.assertIn("report_prepared", app.session_state)
        self.data["products"][0]["benefits"].append("【Mock】新增")  # dataset_id 不變，只改內容
        self.write()
        app.run()
        self.assertNotIn("report_prepared", app.session_state)


class FingerprintTests(unittest.TestCase):
    def test_content_and_id_changes_invalidate(self):
        data = mock_dataset()
        base = report_fingerprint(data, {})
        self.assertEqual(base, report_fingerprint(data, {}, snapshot_digest(data)))
        for key, value in (("dataset_id", "mock_other"), ("as_of", "2026-10-31T09:00:00+08:00")):
            self.assertNotEqual(base, report_fingerprint({**data, key: value}, {}))


if __name__ == "__main__":
    unittest.main()
