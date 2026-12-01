"""階段 2：回答內容檢查（數值出處、禁用字詞、非保證註記）與問答／Demo 快取整合；不連網。

執行：python -B -m unittest discover -s tests -p "test_stage2_*.py" -v
外部套件：無（測試資料皆為虛構，不代表真實市場數值）。
"""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock
import warnings

from services.answer_checks import answer_issues, cn_to_int, ensure_rate_note, has_rate_note
from services.data_service import load_dataset
from services.demo_cache import is_cacheable, lookup, make_entry, save_entries
from services.rag_service import answer_rag_query, choose_top_k, validate_rag_response


def mock_dataset():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_dataset()


def evidence(eid, excerpt, section=None, version=None, date=None, pids=("p_a",)):
    return {"evidence_id": eid, "excerpt": excerpt, "section": section, "source_title": "測試文件",
            "document_version": version, "source_date": date, "product_ids": list(pids)}


DATA = {
    "dataset_id": "t", "data_mode": "real",
    "products": [
        {"product_id": "p_a", "company_name": "甲人壽", "product_name": "甲人壽超好美元終身壽險（U09R0）",
         "eligibility_rules": [{"payment_term_years": 6, "min_issue_age": 0, "max_issue_age": 74,
                                "conditions": None, "evidence_ids": ["E4"]}]},
        {"product_id": "p_b", "company_name": "乙人壽", "product_name": "乙人壽大運美元終身壽險", "eligibility_rules": []},
    ],
    "rates": [
        {"rate_type": "declared", "product_id": "p_a", "period_month": "2026-11", "rate_percent": 4.35, "evidence_ids": ["R1"]},
        {"rate_type": "declared", "product_id": "p_b", "period_month": "2026-11", "rate_percent": 4.2, "evidence_ids": ["R2"]},
    ],
    "evidence": [
        evidence("R1", "宣告年月 115/11　宣告利率 4.35%"),
        evidence("R2", "宣告年月 2026/11　宣告利率 4.20%", pids=("p_b",)),
        evidence("E4", "繳費年期 6年期　投保年齡 0歲~74歲　最低投保金額：6,000美元"),
        evidence("E9", "保單年度末10、年齡49：解約金 305,291.60", section="第 10 年末解約金（保證）"),
        evidence("E16", "增值回饋分享金：6年及8年期繳費者為2.25％", version="2026.09.01 版", date="2026-09-01"),
    ],
}


class NumberTests(unittest.TestCase):
    def check(self, ok, answer, citations, query=""):
        with self.subTest(answer=answer, query=query):
            issues = answer_issues(answer, DATA, citations, query)
            self.assertEqual(not issues, ok, issues)

    def test_percent_formats_and_strictness(self):
        for answer in ("4.35%", "4.350 %", "４.３５％", "百分之四點三五", "百分之4.35"):
            self.check(True, answer, ["R1"])
        for answer in ("4.53%", "4%", "4.3%", "14.35%", "百分之四點五三"):
            self.check(False, answer, ["R1"])
        self.check(True, "6年及8年期為 2.25%", ["E16"])
        self.check(False, "2.25%", ["R1"])  # 出現在未被引用的證據不算

    def test_amounts_are_strict(self):
        for answer in ("305,291.60 美元", "US$305,291.6", "305291.60"):
            self.check(True, answer, ["E9"])
        for answer in ("305,291.61", "305,292", "約 30.5 萬美元", "USD305,291", "352,216.45"):
            self.check(False, answer, ["E9"])
        for answer in ("6,000美元", "6000 美元", "0.6萬美元", "六千美元"):
            self.check(True, answer, ["E4"])
        self.check(False, "8,000美元", ["E4"])

    def test_months_convert_between_calendars(self):
        for answer in ("115/11", "民國115年11月", "2026 年 11 月", "2026-11", "11 月份", "2026年11月共 3 家"):
            self.check(True, answer, ["R1"])
        for answer in ("2026年10月", "民國115年10月", "115/12", "12月", "2025年11月", "2026年14月"):
            self.check(False, answer, ["R1"])
        self.check(True, "2026年9月1日", ["E16"])
        self.check(False, "2026年9月2日", ["E16"])

    def test_ages_and_terms(self):
        for answer in ("0～74 歲", "0 歲至 74 歲", "七十四歲", "投保年齡為0至74", "六年期"):
            self.check(True, answer, ["E4"])
        for answer in ("0~80歲", "投保年齡為 0 至 76", "七十五歲", "10 年期"):
            self.check(False, answer, ["E4"])

    def test_structured_rule_supports_cited_evidence(self):
        data = deepcopy(DATA)
        data["evidence"][2]["excerpt"] = "承保條件見表"
        self.assertEqual(answer_issues("投保年齡 0~74 歲，6 年期", data, ["E4"]), [])

    def test_ids_codes_and_list_numbers_are_not_claims(self):
        self.check(True, "甲人壽（U09R0）[R1]：4.35%", ["R1"])
        self.check(True, "共三家：\n1. 甲 4.35%\n2. 乙 4.20%", ["R1", "R2"])
        self.check(True, "（1）甲（2）乙，共 2 家，見第 8 條、第 3 頁", ["R1"])

    def test_numbers_from_question(self):
        self.check(True, "40 歲可投保，範圍 0~74 歲", ["E4"], "40歲可以投保嗎？")
        self.check(True, "依據未載明 9% 的說法", ["R1"], "宣告利率是 9% 嗎？")
        self.check(False, "是的，宣告利率為 9%", ["R1"], "宣告利率是 9% 嗎？")
        self.check(False, "2026年8月為 4.35%", ["R1"], "2026年8月是多少？")
        self.check(True, "依據未載明2026年8月的利率", ["R1"], "2026年8月是多少？")

    def test_difference_only_from_cited_rates(self):
        self.check(True, "兩者相差 0.15 個百分點", ["R1", "R2"])
        self.check(True, "相差 15 個基點", ["R1", "R2"])
        self.check(False, "相差 0.25%", ["R1", "R2"])
        self.check(False, "相差 0.15%", ["R1"])

    def test_numbers_belong_to_the_mentioned_product(self):
        both = ["R1", "R2"]
        for answer in ("超好 4.35%、大運 4.20%", "超好的 4.35% 高於大運的 4.20%", "超好與大運分別為 4.35% 與 4.20%",
                       "超好與大運為 4.35%、4.20%", "4.35%（超好）、4.20%（大運）", "4.35% 的是超好，4.20% 的是大運",
                       "大運未達 4.35%", "大運低於 4.35%", "依據未載明大運為 4.35%", "超好 4.35%，另一家為 4.20%",
                       "超好 4.35%、其他為 4.20%", "大運比超好低 0.15%", "| 超好 | 4.35% |\n| 大運 | 4.20% |",
                       "超好（2026 年 11 月，4.35%）、大運（2026 年 11 月，4.20%）"):
            self.check(True, answer, both)
        for answer in ("大運的宣告利率為 4.35%", "超好 4.20%、大運 4.35%", "超好的 4.35% 高於大運的 4.35%",
                       "大運於 2026 年 11 月，宣告利率為 4.35%", "- 大運：4.35%"):
            self.check(False, answer, both)
        # 公司名對應多商品、證據沒有商品關聯時放寬
        data = deepcopy(DATA)
        data["products"][1]["company_name"] = "甲人壽"
        self.assertEqual(answer_issues("甲人壽為 4.35% 或 4.20%", data, both), [])
        data["evidence"][0]["product_ids"] = []
        self.assertEqual(answer_issues("大運宣告利率 4.35%", data, both), [])

    def test_ages_belong_to_the_mentioned_product(self):
        data = deepcopy(DATA)
        data["evidence"].append(evidence("E5", "投保年齡 0歲~70歲", pids=("p_b",)))
        for answer in ("超好 0~74 歲、大運 0~70 歲", "40 歲可投保大運"):
            self.assertEqual(answer_issues(answer, data, ["E4", "E5"], "40 歲可以買嗎？"), [], answer)
        for answer in ("大運 0~74 歲", "超好 0~74 歲、大運 0~74 歲"):
            self.assertIn("大運", "".join(answer_issues(answer, data, ["E4", "E5"])), answer)

    def test_chinese_numerals(self):
        self.assertEqual([cn_to_int(t) for t in ("七十四", "十", "一百零五", "三萬五千", "二〇")], [74, 10, 105, 35000, 20])


class WordingTests(unittest.TestCase):
    def test_forbidden_terms_and_negation(self):
        for answer in ("這是最好的商品", "非常推薦", "不僅是首選", "不是普通而是最好的", "報酬率較高", "未來最佳選擇", "無疑推薦"):
            with self.subTest(answer=answer):
                self.assertTrue(answer_issues(answer, DATA, ["R1"]))
        for answer in ("宣告利率不是保證報酬或 IRR", "並非報酬率", "依據無法判斷哪一家最好", "「哪一家最好」無法判斷", "不提供推薦"):
            with self.subTest(answer=answer):
                self.assertEqual(answer_issues(answer, DATA, ["R1"]), [])

    def test_guarantee_claim_is_blocked(self):
        for answer in ("宣告利率4.35%為保證利率", "宣告利率固定不變"):
            self.assertTrue(answer_issues(answer, DATA, ["R1"]), answer)
        for answer in ("宣告利率並非保證利率", "宣告利率不是固定不變", "宣告利率是否為保證？並非保證"):
            self.assertEqual(answer_issues(answer, DATA, ["R1"]), [], answer)

    def test_note_added_only_when_missing(self):
        cases = {
            "宣告利率為 4.35%。": "宣告利率為 4.35%（非保證，可能調整）。",
            "宣告利率如下：\n- 甲 4.35%\n- 乙 4.20%": "宣告利率如下（非保證，可能調整）：\n- 甲 4.35%\n- 乙 4.20%",
            "依假設宣告利率4.20%試算。": "依假設宣告利率4.20%試算（非保證試算）。",
        }
        for before, after in cases.items():
            self.assertEqual(ensure_rate_note(before), after)
        for text in (*cases.values(), "宣告利率 4.35%，此利率非保證，可能調整。", "宣告利率 4.35%。（非保證，可能調整）",
                     "預定利率 2.25%。", "宣告利率依公告辦理。"):
            self.assertEqual(ensure_rate_note(text), text)

    def test_product_type_name_is_not_a_note(self):
        text = "美元利率變動型終身壽險宣告利率 4.35%，非保證。"
        self.assertFalse(has_rate_note(text))
        self.assertTrue(has_rate_note(ensure_rate_note(text)))

    def test_note_is_idempotent_for_tables(self):
        noted = ensure_rate_note("| 商品 | 宣告利率 |\n| 甲 | 4.35% |")
        self.assertTrue(has_rate_note(noted))
        self.assertEqual(ensure_rate_note(noted), noted)


class RagIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.dataset = mock_dataset()

    def ask(self, answer, citations=("mock_evidence_007",), query="模擬甲傳承方案的宣告利率？"):
        items = [{"evidence_id": eid, "score": 0.9,
                  "excerpt": next(e["excerpt"] for e in self.dataset["evidence"] if e["evidence_id"] == eid)}
                 for eid in citations]
        return answer_rag_query(query, self.dataset, retriever=MagicMock(search=MagicMock(return_value=items)),
                                mock_llm_response=json.dumps({"answer": answer, "citations": list(citations),
                                                              "has_sufficient_evidence": True}))

    def test_wrong_number_and_banned_word_are_intercepted(self):
        for answer, reason in (("宣告利率為 3.50%（非保證，可能調整）。", "3.50%"), ("這是最好的商品。", "最好"),
                               ("宣告利率 3.10% 為保證利率。", "保證")):
            result = self.ask(answer)
            self.assertEqual((result["status"], result["citations"]), ("validation_failed", []), answer)
            self.assertIn(reason, result["error_message"])
            self.assertNotIn(answer, result["answer"])

    def test_missing_note_is_appended_not_blocked(self):
        result = self.ask("2026 年 10 月宣告利率為 3.1%。")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["answer"], "2026 年 10 月宣告利率為 3.1%（非保證，可能調整）。")

    def test_validate_signature_stays_compatible(self):
        raw = json.dumps({"answer": "依原文說明", "citations": ["mock_evidence_001"], "has_sufficient_evidence": True})
        self.assertTrue(validate_rag_response(raw, {"mock_evidence_001"}, self.dataset)[0])

    def test_top_k_follows_product_count_only_for_cross_product_questions(self):
        def dataset(count):
            return {"products": [{"product_id": f"p{i}", "company_name": f"{c}人壽", "product_name": f"{c}人壽超{c}美元壽險"}
                                 for i, c in enumerate("甲乙丙丁戊己庚辛壬癸"[:count])]}
        question = "各家投保年齡為何？"
        self.assertEqual([choose_top_k(question, dataset(n)) for n in (1, 3, 5, 10)], [3, 3, 5, 8])
        self.assertEqual(choose_top_k("超甲的投保年齡為何？", dataset(5)), 3)
        self.assertEqual(choose_top_k("超甲有哪些年期？", dataset(5)), 3)
        retriever = MagicMock(search=MagicMock(return_value=[]))
        answer_rag_query("各家投保年齡為何？", self.dataset, retriever=retriever)
        self.assertEqual(retriever.search.call_args.kwargs["top_k"], 6)
        answer_rag_query("各家投保年齡為何？", self.dataset, retriever=retriever, top_k=2)
        self.assertEqual(retriever.search.call_args.kwargs["top_k"], 2)


class DemoCacheRecheckTests(unittest.TestCase):
    def setUp(self):
        self.dataset = mock_dataset()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "cache.json"
        self.source = next(e for e in self.dataset["evidence"] if e["evidence_id"] == "mock_evidence_007")

    def result(self, answer):
        return {"status": "success", "query": "題目", "answer": answer, "citations": ["mock_evidence_007"],
                "retrieved_evidence": [{"evidence_id": "mock_evidence_007", "excerpt": self.source["excerpt"], "score": 0.9}],
                "verification_passed": True, "is_mock": True, "created_at": "2026-11-05T10:00:00+00:00"}

    def lookup(self, answer):
        save_entries([make_entry(self.result(answer), dataset_id=self.dataset["dataset_id"], model="m")], self.path)
        before = self.path.read_bytes()
        entry = lookup("題目", self.dataset, self.path)
        self.assertEqual(self.path.read_bytes(), before)
        return entry

    def test_lookup_reapplies_content_checks(self):
        self.assertIsNone(self.lookup("宣告利率為 3.50%。"))
        self.assertIsNone(self.lookup("推薦這張保單。"))
        entry = self.lookup("宣告利率為 3.10%。")
        self.assertEqual(entry["answer"], "宣告利率為 3.10%（非保證，可能調整）。")

    def test_is_cacheable_checks_content_when_dataset_given(self):
        bad = self.result("宣告利率為 3.50%。")
        self.assertFalse(is_cacheable(bad, self.dataset))
        self.assertTrue(is_cacheable(self.result("宣告利率為 3.10%。"), self.dataset))


if __name__ == "__main__":
    unittest.main()
