"""階段 4 測試：人工校對清單（review_queue）與套用校對結果（apply_review）；只用暫存假資料，不連網。

執行：python -B -m unittest discover -s tests -p "test_stage4_*.py" -v
外部套件：jsonschema（透過 services.validation）。
"""

import contextlib
import copy
import csv
import io
import json
import os
import tempfile
import unittest
import unittest.mock
from datetime import date
from pathlib import Path

from services.data_service import load_schema
from services.validation import validate_dataset
from tools import apply_review, review_queue
from tools.review_queue import CSV_COLUMNS, csv_safe, csv_unsafe, evidence_hash

AS_OF = "2026-11-05T18:00:00+08:00"
NEW_AS_OF = "2026-11-10T18:00:00+08:00"
REVIEWED = "2026-11-09T10:00:00+08:00"


def evidence(evidence_id, excerpt, **changes):
    item = {"evidence_id": evidence_id, "is_mock": False, "source_type": "pdf", "source_title": "測試 DM",
            "source_url": None, "local_path": "data/real/docs/t.pdf", "source_date": "2026-06-01",
            "captured_at": "2026-11-02T10:00:00+08:00", "document_version": "測試版", "page": 1, "section": None,
            "excerpt": excerpt, "product_ids": ["prd_t"], "human_review_status": "unreviewed",
            "reviewed_by": None, "reviewed_at": None}
    item.update(changes)
    return item


def make_dataset():
    return {
        "schema_version": "1.0.0", "dataset_id": "test_v1", "data_mode": "real", "mock_notice": None, "as_of": AS_OF,
        "products": [{
            "product_id": "prd_t", "is_mock": False, "company_id": "co_t", "company_name": "測試人壽",
            "product_name": "測試美元終身壽險", "product_type": "interest_sensitive_whole_life", "currency": "USD",
            "eligibility_rules": [{"payment_term_years": 6, "min_issue_age": 0, "max_issue_age": 75,
                                   "conditions": None, "evidence_ids": ["EV1"]}],
            "benefits": [], "channels": ["測試通路"], "launched_on": "2026-01-01", "discontinued_on": None,
            "evidence_ids": ["EV1", "EV2"]}],
        "rates": [{"rate_id": "rate_t_202611", "is_mock": False, "product_id": "prd_t", "rate_type": "declared",
                   "rate_percent": 4.0, "period_month": "2026-11", "effective_from": "2026-11-01",
                   "effective_to": None, "applicable_conditions": None, "evidence_ids": ["EV3"]}],
        "news": [], "insights": [], "investigations": [],
        "evidence": [
            evidence("EV1", "6年期 0~75歲"),
            evidence("EV2", "增值回饋分享金：6年期為9.99％", section="預定利率（6年期）",
                     local_path="data/real/docs/missing.pdf"),
            evidence("EV3", "宣告年月 115/11　宣告利率 4.00%", source_type="official_page", local_path=None,
                     page=None, source_url="https://example.com/rate"),
            evidence("doc_t_p001_001", "6年期 0~75歲 1萬美元"),
            evidence("doc_t_p001_002", "10年期 0~70歲 2萬美元"),
            evidence("doc_t_p002_001", "未被引用的段落", page=2),
        ],
    }


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "data/real/docs").mkdir(parents=True)
        (self.root / "data/real/docs/t.pdf").write_bytes(b"pdf")
        self.dataset = make_dataset()

    def queue(self, **options):
        report = validate_dataset(self.dataset, load_schema())
        self.assertEqual(report["errors"], [])
        options = {"files_root": self.root, "check_date": date(2026, 12, 1), **options}
        rows, summary = review_queue.build_queue(self.dataset, report, **options)
        return {(r["對象種類"], r["ID"]): r for r in rows}, rows, summary

    def call(self, module, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = module.main([str(a) for a in args])
        return code, out.getvalue() + err.getvalue()


class ReviewQueueTest(Base):
    def test_highest_priority_rows(self):
        index, rows, summary = self.queue()
        row = index["證據", "EV2"]
        self.assertEqual(rows[0]["ID"], "EV2")
        self.assertEqual(row["優先級"], "P0")
        self.assertIn("source_file_missing", row["問題代碼"])
        self.assertIn("section_mismatch", row["問題代碼"])
        self.assertEqual(summary["missing_files"], {"data/real/docs/missing.pdf": ["EV2"]})

    def test_missing_rule_lagging_rate_and_empty_fields(self):
        index, _, summary = self.queue()
        self.assertIn("10年期 0~70歲", index["投保規則", "prd_t#10年期"]["問題"])
        self.assertNotIn(("投保規則", "prd_t#6年期"), index)
        self.assertIn("rates_lagging", index["利率", "prd_t（最新月份）"]["問題代碼"])
        self.assertEqual(index["商品", "prd_t"]["問題"], "欄位缺漏：benefits")
        self.assertEqual(summary["rows"], len(index))

    def test_rate_not_lagging_in_same_month(self):
        index, _, _ = self.queue(check_date=date(2026, 11, 30))
        self.assertNotIn(("利率", "prd_t（最新月份）"), index)

    def test_rule_age_mismatch(self):
        self.dataset["products"][0]["eligibility_rules"][0]["max_issue_age"] = 74
        index, _, _ = self.queue()
        self.assertIn("rule_mismatch", index["投保規則", "prd_t#6年期"]["問題代碼"])

    def test_rate_mismatch_with_cited_excerpt(self):
        self.dataset["rates"][0].update(rate_percent=4.1, period_month="2026-10", effective_from=None)
        index, _, _ = self.queue()
        row = index["利率", "rate_t_202611"]
        self.assertEqual(row["優先級"], "P0")
        self.assertEqual(row["問題代碼"].count("rate_mismatch"), 2)

    def test_auto_segments_counted_unless_requested(self):
        index, _, summary = self.queue()
        self.assertIn(("證據", "doc_t_p001_002"), index)  # 缺漏規則所依據的段落要列出
        self.assertNotIn(("證據", "doc_t_p002_001"), index)
        self.assertEqual(summary["auto_segments_uncited"], 2)
        index, _, _ = self.queue(include_auto=True)
        self.assertEqual(index["證據", "doc_t_p002_001"]["優先級"], "P3")

    def test_excerpt_checked_against_parsed_segments(self):
        self.dataset["evidence"][0].update(excerpt="6年期：0~75歲；整理過的文字")
        index, _, _ = self.queue()
        self.assertIn("excerpt_not_found", index["證據", "EV1"]["問題代碼"])
        self.dataset["evidence"][0].update(excerpt="6年期 0~75歲", page=2)
        index, _, _ = self.queue()
        self.assertIn("page_mismatch", index["證據", "EV1"]["問題代碼"])

    def test_confirmed_evidence_not_listed_and_rejected_flagged(self):
        review = {"reviewed_by": "測試者", "reviewed_at": "2026-11-03T10:00:00+08:00"}
        self.dataset["evidence"][0].update(human_review_status="confirmed", **review)
        self.dataset["evidence"][2].update(human_review_status="rejected", **review)
        index, _, _ = self.queue()
        self.assertNotIn(("證據", "EV1"), index)
        self.assertIn("rejected_but_cited", index["證據", "EV3"]["問題代碼"])

    def test_parse_term_ages_formats(self):
        parsed = review_queue.parse_term_ages("2年期/6年期 0歲~74歲、8年期 0歲~72歲；繳費年期 9年期　投保年齡 1歲～70歲")
        self.assertEqual([p[:3] for p in parsed], [(2, 0, 74), (6, 0, 74), (8, 0, 72), (9, 1, 70)])
        self.assertEqual(review_queue.parse_term_ages("繳費年期：6/10年期性別及年齡"), [])

    def test_csv_formula_protection_roundtrip(self):
        for text in ("=1+1", "+1", "-1", "@x", "＝1", "  =1", "\t=1"):
            self.assertTrue(csv_safe(text).startswith("'"), text)
            self.assertEqual(csv_unsafe(csv_safe(text)), text)
        self.assertEqual(csv_safe("6年期"), "6年期")
        self.assertEqual(csv_unsafe("'一般引號"), "'一般引號")

    def test_cli_writes_bom_csv_and_protects_existing(self):
        source, out = self.root / "ds.json", self.root / "q.csv"
        self.dataset["evidence"][0]["excerpt"] = "=HYPERLINK(1)"
        source.write_text(json.dumps(self.dataset, ensure_ascii=False), encoding="utf-8")
        before = source.read_bytes()
        args = [source, "--out", out, "--summary", self.root / "s.json", "--files-root", self.root,
                "--check-date", "2026-12-01"]
        self.assertEqual(self.call(review_queue, *args)[0], 0)
        self.assertTrue(out.read_bytes().startswith(b"\xef\xbb\xbf"))
        with out.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(list(rows[0]), CSV_COLUMNS)
        self.assertIn("'=HYPERLINK(1)", [r["原文片段"] for r in rows])
        self.assertTrue(all(r["校對結果"] == r["校對者"] == r["校對時間"] == "" for r in rows))
        out.write_text("B 已填", encoding="utf-8")
        self.assertEqual(self.call(review_queue, *args)[0], 2)
        self.assertEqual(out.read_text(encoding="utf-8"), "B 已填")
        self.assertEqual(self.call(review_queue, source, "--out", source, "--force")[0], 2)
        for official in ("data/real/dataset.json", "DATA/Real/Dataset.JSON"):
            self.assertEqual(self.call(review_queue, source, "--out", self.root / official, "--force")[0], 2)
        self.assertEqual(source.read_bytes(), before)

    def test_invalid_snapshot_writes_nothing(self):
        self.dataset["products"][0]["evidence_ids"].append("不存在")
        source = self.root / "ds.json"
        source.write_text(json.dumps(self.dataset, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.call(review_queue, source, "--out", self.root / "q.csv")[0], 1)
        self.assertFalse((self.root / "q.csv").exists())


class ApplyReviewTest(Base):
    def row(self, evidence_id, result="confirmed", by="測試者", at=REVIEWED, **changes):
        item = next((e for e in self.dataset["evidence"] if e["evidence_id"] == evidence_id), None)
        return {"對象種類": "證據", "ID": evidence_id, "內容雜湊": evidence_hash(item) if item else "",
                "校對結果": result, "校對者": by, "校對時間": at, **changes}

    def apply(self, *rows, dataset_id="test_v2", as_of=NEW_AS_OF):
        return apply_review.apply_review(self.dataset, list(rows), dataset_id=dataset_id, as_of=as_of)

    def assert_rejected(self, text, *rows):
        result, outcome = self.apply(*rows)
        self.assertEqual(outcome["applied"], [])
        self.assertIn(text, outcome["rejected"][0][1])
        self.assertEqual(result["evidence"], self.dataset["evidence"])

    def test_only_review_fields_change(self):
        before = copy.deepcopy(self.dataset)
        result, outcome = self.apply(self.row("EV1"), self.row("EV2", "rejected"), self.row("EV3", "", "", ""))
        self.assertEqual(self.dataset, before)
        self.assertEqual(outcome["applied"], [("EV1", "confirmed"), ("EV2", "rejected")])
        self.assertEqual([evidence_hash(e) for e in result["evidence"]], [evidence_hash(e) for e in before["evidence"]])
        for key in before.keys() - {"evidence", "dataset_id", "as_of"}:
            self.assertEqual(result[key], before[key])
        self.assertEqual((result["dataset_id"], result["as_of"]), ("test_v2", NEW_AS_OF))
        self.assertEqual(result["evidence"][0]["reviewed_by"], "測試者")
        self.assertEqual(result["evidence"][2]["human_review_status"], "unreviewed")
        self.assertEqual(validate_dataset(result, load_schema())["errors"], [])

    def test_rejects_bad_rows(self):
        self.assert_rejected("只接受", self.row("EV1", "ok"))
        self.assert_rejected("只接受", self.row("EV1", "unreviewed"))
        self.assert_rejected("只接受", self.row("EV1", ""))
        self.assert_rejected("缺少校對者", self.row("EV1", by=""))
        self.assert_rejected("含時區", self.row("EV1", at="2026-11-09T10:00:00"))
        self.assert_rejected("含時區", self.row("EV1", at="2026/11/9 10:00"))
        self.assert_rejected("", self.row("EV1", at="2026-13-09T10:00:00+08:00"))
        self.assert_rejected("晚於 as_of", self.row("EV1", at="2026-11-10T18:00:01+08:00"))
        self.assert_rejected("早於證據擷取", self.row("EV1", at="2026-11-01T10:00:00+08:00"))
        self.assert_rejected("沒有這筆證據", self.row("沒有"))

    def test_rejects_changed_content_and_existing_review(self):
        row = self.row("EV1")
        self.dataset["evidence"][0]["excerpt"] += "（已改）"
        self.assert_rejected("雜湊不符", row)
        self.assert_rejected("雜湊不符", self.row("EV1", 內容雜湊=""))
        self.dataset["evidence"][0].update(human_review_status="rejected", reviewed_by="甲",
                                           reviewed_at="2026-11-03T10:00:00+08:00")
        self.assert_rejected("已有複核紀錄", self.row("EV1"))

    def test_conflict_and_duplicate(self):
        self.assert_rejected("不同的校對結果", self.row("EV1"), self.row("EV1", "rejected"))
        self.assert_rejected("不同的校對結果", self.row("EV1"), self.row("EV1", by="另一人"))
        _, outcome = self.apply(self.row("EV1"), self.row("EV1"))
        self.assertEqual(outcome["applied"], [("EV1", "confirmed")])

    def test_non_evidence_rows_ignored(self):
        _, outcome = self.apply(self.row("prd_t", 對象種類="商品"), self.row("EV1"))
        self.assertEqual(len(outcome["ignored"]), 1)
        self.assertEqual(len(outcome["applied"]), 1)

    def test_requires_new_id_and_later_as_of(self):
        for options in ({"dataset_id": "test_v1"}, {"dataset_id": " "}, {"as_of": AS_OF},
                        {"as_of": "2026-11-10T18:00:00"}, {"as_of": "2026-11-04T18:00:00+08:00"}):
            with self.subTest(options), self.assertRaises(ValueError):
                self.apply(self.row("EV1"), **options)

    def write_inputs(self, *rows):
        source, review = self.root / "ds.json", self.root / "review.csv"
        source.write_text(json.dumps(self.dataset, ensure_ascii=False), encoding="utf-8")
        with review.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        return source, review

    def cli(self, source, review, out, *extra):
        return self.call(apply_review, source, review, "--out", out, "--dataset-id", "test_v2",
                         "--as-of", NEW_AS_OF, *extra)

    def test_cli_from_generated_queue(self):
        source, _ = self.write_inputs(self.row("EV1"))
        queue, out = self.root / "q.csv", self.root / "out.json"
        self.call(review_queue, source, "--out", queue, "--files-root", self.root, "--check-date", "2026-12-01")
        with queue.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        for row in rows:
            if row["ID"] == "EV1":
                row.update(校對結果="confirmed", 校對者="測試者", 校對時間=REVIEWED)
        review_queue.write_csv([{k: csv_unsafe(v) for k, v in r.items()} for r in rows], queue)
        code, text = self.cli(source, queue, out)
        self.assertEqual(code, 0, text)
        saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(saved["evidence"][0]["human_review_status"], "confirmed")

    def test_cli_output_protection(self):
        source, review = self.write_inputs(self.row("EV1"))
        before = source.read_bytes(), review.read_bytes()
        out = self.root / "out.json"
        out.write_text("舊檔", encoding="utf-8")
        self.assertEqual(self.cli(source, review, out)[0], 2)
        self.assertEqual(out.read_text(encoding="utf-8"), "舊檔")
        self.assertEqual(self.cli(source, review, out, "--force")[0], 0)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["dataset_id"], "test_v2")
        for target in (source, review, self.root / "data/real/dataset.json"):
            self.assertEqual(self.cli(source, review, target, "--force")[0], 2)
        linked = self.root / "linked.json"
        try:
            os.link(source, linked)
        except OSError:
            pass
        else:
            self.assertEqual(self.cli(source, review, linked, "--force")[0], 2)
        self.assertEqual((source.read_bytes(), review.read_bytes()), before)

    def test_cli_partial_strict_and_nothing_applied(self):
        source, review = self.write_inputs(self.row("EV1"), self.row("EV2", "bad"))
        self.assertEqual(self.cli(source, review, self.root / "a.json", "--strict")[0], 1)
        self.assertFalse((self.root / "a.json").exists())
        self.assertEqual(self.cli(source, review, self.root / "a.json")[0], 3)
        self.assertTrue((self.root / "a.json").exists())
        source, review = self.write_inputs(self.row("EV1", "", "", ""))
        self.assertEqual(self.cli(source, review, self.root / "b.json")[0], 1)
        self.assertFalse((self.root / "b.json").exists())

    def test_cli_validation_failure_writes_nothing(self):
        source, review = self.write_inputs(self.row("EV1"))
        with unittest.mock.patch.object(apply_review, "validate_dataset", side_effect=[
                {"errors": [], "warnings": []},
                {"errors": [{"code": "x", "path": "/", "message": "假錯誤"}], "warnings": []}]):
            self.assertEqual(self.cli(source, review, self.root / "a.json")[0], 1)
        self.assertFalse((self.root / "a.json").exists())

    def test_cli_rejects_bad_inputs(self):
        source, review = self.write_inputs({"ID": "EV1"})
        self.assertEqual(self.cli(source, review, self.root / "a.json")[0], 2)
        review.write_bytes("對象種類,ID\n證據,EV1\n".encode("cp950"))
        code, text = self.cli(source, review, self.root / "a.json")
        self.assertEqual(code, 2)
        self.assertIn("UTF-8", text)
        self.dataset["products"][0]["evidence_ids"].append("不存在")
        source, review = self.write_inputs(self.row("EV1"))
        self.assertEqual(self.cli(source, review, self.root / "a.json")[0], 2)
        self.assertFalse((self.root / "a.json").exists())


if __name__ == "__main__":
    unittest.main()
