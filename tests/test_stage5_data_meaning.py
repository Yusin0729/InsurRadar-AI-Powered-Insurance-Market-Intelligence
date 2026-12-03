"""年期歸屬、分享金名目、保證解約金檢查與畫面／報告加註的測試；不連網。

執行：python -B -m unittest discover -s tests -p test_stage5_data_meaning.py -v
外部套件：無（測試資料皆為虛構，不代表真實市場數值）。
"""

from copy import deepcopy
import json
import unittest

from services.answer_checks import BONUS_NOTE, answer_issues, ensure_rate_note
from services.data_service import format_benefits, is_acceptance_unconfirmed, load_dataset
from services.demo_cache import DEMO_QUESTIONS
from services.llm_service import prepare_analysis_context, validate_and_sanitize_insights
from services.report_service import build_markdown_report
from ui.cards import MISSING_FIELD_LABELS
from ui.comparison import product_rows, side_by_side


def evidence(eid, excerpt, section=None, pids=("p_b",)):
    return {"evidence_id": eid, "excerpt": excerpt, "section": section, "source_title": "測試文件",
            "document_version": None, "source_date": None, "product_ids": list(pids)}


def rule(term, low, high, eid):
    return {"payment_term_years": term, "min_issue_age": low, "max_issue_age": high,
            "conditions": None, "evidence_ids": [eid]}


DATA = {
    "dataset_id": "t", "data_mode": "real", "rates": [],
    "products": [
        {"product_id": "p_a", "company_name": "甲人壽", "product_name": "甲人壽臻愛美元終身壽險",
         "eligibility_rules": [rule(6, 0, 75, "A1"), rule(10, 0, 70, "A1")]},
        {"product_id": "p_b", "company_name": "乙人壽", "product_name": "乙人壽大運美元終身壽險",
         "eligibility_rules": [rule(2, 0, 74, "B1"), rule(6, 0, 74, "B1"), rule(8, 0, 72, "B1")]},
    ],
    "evidence": [
        evidence("A1", "6年期 0~75歲 10年期 0~70歲", pids=("p_a",)),
        evidence("B1", "投保年齡：2年/6年期 0歲~74歲 8年期 0歲~72歲"),
        evidence("B2", "宣告利率減去本契約預定利率(2年期繳費者為1.5％；6年及8年期繳費者為2.25％)之差值為增值回饋分享金",
                 section="預定利率（2年期、6年期、8年期）"),
        evidence("OLD", "增值回饋分享金：6年及8年期繳費者為2.25％", section="預定利率（6年期、8年期）"),
        evidence("BONUS", "增值回饋分享金：6年期為2.25％", section="分享金"),
        evidence("S1", "保單年度末 10 基本保險金額 保單現金價值（解約金）(B) 305,291.60", section="第 10 年末解約金（基本保險金額欄）"),
        evidence("S2", "第 10 年末解約金 305,291.60", section="第 10 年末解約金（保證）"),
        evidence("S3", "解約金合計 352,216.45（非保證給付）"),
    ],
}


class MeaningTests(unittest.TestCase):
    def check(self, ok, answer, citations, query=""):
        with self.subTest(answer=answer):
            issues = answer_issues(answer, DATA, citations, query)
            self.assertEqual(not issues, ok, issues)

    def test_age_must_match_term(self):
        for answer in ("甲人壽臻愛 10 年期投保年齡 0～70 歲", "臻愛 6 年期 0～75 歲、10 年期 0～70 歲",
                       "臻愛 0～75 歲（6 年期）、0～70 歲（10 年期）", "臻愛 6 年期與 10 年期分別為 75 歲、70 歲",
                       "臻愛 10 年期並非 75 歲", "10年期投保年齡為0至70歲", "臻愛六年期最高 75 歲，十年期最高 70 歲",
                       "臻愛 6 年期及 10 年期的年齡上限為 75 歲與 70 歲"):
            self.check(True, answer, ["A1"])
        for answer in ("甲人壽臻愛 10 年期投保年齡 0～75 歲", "臻愛 6 年期 0～70 歲、10 年期 0～75 歲",
                       "臻愛 0～70 歲（6 年期）", "10年期投保年齡為0至75歲", "臻愛十年期最高 75 歲"):
            self.check(False, answer, ["A1"])
        self.check(True, "75 歲不在臻愛 10 年期的範圍，上限為 70 歲", ["A1"], "75歲可以投保臻愛10年期嗎？")

    def test_multi_product_ages(self):
        answer = "各家如下：乙人壽大運（2年期/6年期為0歲至74歲，8年期為0歲至72歲）、甲人壽臻愛（6年期為0歲至75歲，10年期為0歲至70歲）。"
        self.check(True, answer, ["A1", "B1"])
        self.check(False, "乙人壽大運 8 年期為 0～74 歲。甲人壽臻愛 6 年期為 0～75 歲。", ["A1", "B1"])

    def test_percent_must_match_term(self):
        for answer in ("大運 6 年期預定利率為 2.25%", "大運預定利率：2年期 1.5%、6年及8年期 2.25%",
                       "大運預定利率為 1.5%（2 年期）、2.25%（6、8 年期）", "大運 2、6、8 年期預定利率依序為 1.5%、2.25%、2.25%"):
            self.check(True, answer, ["B2"])
        for answer in ("大運 6 年期預定利率為 1.5%", "大運預定利率：2年期 2.25%、6年及8年期 1.5%"):
            self.check(False, answer, ["B2"])

    def test_scheduled_rate_is_not_bonus(self):
        self.check(True, "大運增值回饋分享金依宣告利率減去預定利率（6年期 2.25%）之差值計算", ["B2"])
        self.check(True, "大運預定利率 2.25% 並不是增值回饋分享金", ["B2"])
        self.check(True, "大運 6 年期增值回饋分享金為 2.25%", ["BONUS"])
        for answer in ("大運 6 年期增值回饋分享金為 2.25%", "大運提供 2.25% 的增值回饋分享金"):
            self.check(False, answer, ["B2"])
            self.check(False, answer, ["OLD"])  # 章節為預定利率的舊證據不得支持分享金的說法

    def test_surrender_value_guarantee(self):
        for answer in ("第 10 年末的保證解約金為 305,291.60", "第 10 年末解約金 305,291.60 為保證金額",
                       "保證現金價值（解約金）為 305,291.60", "解約金（保證）305,291.60",
                       "分享金不是保證，但保證解約金為 305,291.60"):
            self.check(False, answer, ["S1"])
            self.check(True, answer, ["S2"])
        for answer in ("第 10 年末解約金為 305,291.60", "原文未標示為保證解約金，數值為 305,291.60",
                       "第 10 年末解約金為 305,291.60，依據沒有載明保證"):
            self.check(True, answer, ["S1"])
        self.check(True, "解約金為 305,291.60，原文未標示為保證；含分享金者依假設宣告利率試算，非保證", ["S1"])
        self.check(False, "未來宣告利率為保證", ["S1"])
        self.check(True, "解約金合計 352,216.45 為非保證試算", ["S3"])
        self.check(False, "保證解約金 352,216.45", ["S3"])

    def test_bonus_note_is_added_once(self):
        noted = ensure_rate_note("保障包含增值回饋分享金。")
        self.assertTrue(noted.endswith(BONUS_NOTE))
        self.assertEqual(ensure_rate_note(noted), noted)
        kept = "增值回饋分享金非保證。"
        self.assertEqual(ensure_rate_note(kept), kept)
        mixed = ensure_rate_note("宣告利率 4.35%（非保證，可能調整）。另有增值回饋分享金。")
        self.assertIn(BONUS_NOTE, mixed)

    def test_insights_use_same_checks(self):
        data = load_dataset()
        rates = prepare_analysis_context(data)["rates_lookup"]
        def run(statement):
            item = {"title": "增值回饋分享金觀察", "statement": statement, "product_ids": ["mock_product_001"],
                    "evidence_ids": ["mock_evidence_001"]}
            return validate_and_sanitize_insights(json.dumps([item]), data, rates)
        accepted, rejected = run("此商品提供保證解約金。")
        self.assertEqual(accepted, [])
        self.assertIn("保證", "".join(rejected[0]["reasons"]))
        accepted, _ = run("此商品列有增值回饋分享金。")
        self.assertEqual(accepted[0]["statement"], "此商品列有增值回饋分享金。\n" + BONUS_NOTE)


class DisplayTests(unittest.TestCase):
    def setUp(self):
        self.data = deepcopy(load_dataset())
        self.product = self.data["products"][0]
        self.product["benefits"] = ["身故保險金", "增值回饋分享金"]
        self.product["eligibility_rules"][0]["conditions"] = "目前是否仍受理投保未確認；最低 1 萬"

    def test_product_rows_and_table(self):
        row = product_rows([self.product])[0]
        self.assertIn("增值回饋分享金（非保證）", row["保障特色"])
        self.assertIn("（未確認受理）", row["繳費年期與投保年齡"])
        table = side_by_side([self.product], [], [], None)
        column = next(iter(table.values()))
        self.assertIn("增值回饋分享金（非保證）", column["保障特色"])
        self.assertIn("是否仍受理投保未確認", column["繳費年期與投保年齡"])
        self.assertEqual(self.product["benefits"][1], "增值回饋分享金")  # 不改寫快照

    def test_report_benefits(self):
        markdown = build_markdown_report(self.data, {}, generated_at="2026-12-02T10:00:00+08:00")["markdown"]
        self.assertIn("身故保險金；增值回饋分享金（非保證）", markdown)
        self.product["benefits"] = []
        self.assertEqual(format_benefits(self.product), "")

    def test_flags_and_labels(self):
        self.assertFalse(is_acceptance_unconfirmed({"conditions": None}))
        self.assertFalse(any("保證" in label.replace("非保證", "") for label in MISSING_FIELD_LABELS.values()))
        self.assertFalse(any("保證" in question for question in DEMO_QUESTIONS))


if __name__ == "__main__":
    unittest.main()
