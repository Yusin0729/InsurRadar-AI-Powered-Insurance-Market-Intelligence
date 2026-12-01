"""把 B 組填回的校對清單套到「候選」快照；只寫複核欄位，不改任何數值或原文。

用法（在專案根目錄）：
    python -m tools.apply_review 候選快照.json 填好的清單.csv --out 新候選快照.json `
        --dataset-id candidate_YYYY_MM_DD_vN --as-of 2026-12-03T18:00:00+08:00

規則：
- 只處理「證據」列；校對結果只接受 confirmed／rejected，校對者必填，校對時間須含時區，
  不早於證據擷取時間、不晚於 --as-of。三欄全空視為尚未校對，略過。
- 內容雜湊與目前快照不符（清單產生後內容已變）、已有複核紀錄、或同一證據填出不同結果時，拒絕該證據。
- 有被拒絕的列仍會套用其他列，結束碼為 3；加 --strict 則任一列被拒絕就不寫檔。
- 必須換新的 dataset_id，as_of 必須晚於原快照。輸出不可是輸入檔或正式快照 data/real/dataset.json；
  既有檔案要加 --force 才覆寫。驗證有錯誤時不寫檔。
- 套用後 dataset_id 已改變：要當正式快照使用時，須重建向量索引（build_index）與 Demo 快取（build_demo_cache）。

外部套件：jsonschema（透過 services.validation）。
"""

from __future__ import annotations

import argparse
import collections
import copy
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from services.data_service import load_schema
from services.validation import validate_dataset
from tools.review_queue import csv_unsafe, evidence_hash, is_official_snapshot, same_file

REQUIRED_COLUMNS = {"對象種類", "ID", "內容雜湊", "校對結果", "校對者", "校對時間"}
TIME_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)")


def parse_time(text: str) -> datetime:
    """解析含時區的時間（格式與 services.validation 相同）；不符時拋 ValueError。"""
    if not TIME_PATTERN.fullmatch(text):
        raise ValueError(f"時間須為含時區的 ISO 格式，例如 2026-12-02T10:00:00+08:00：{text!r}")
    return datetime.fromisoformat(text.upper())


def read_review(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"校對清單缺少欄位：{'、'.join(sorted(missing))}")
        return [{key: csv_unsafe((value or "").strip()) for key, value in row.items() if key} for row in reader]


def _row_problem(evidence: dict[str, Any] | None, rows: list[dict[str, str]], as_of: datetime) -> str | None:
    """回傳拒絕原因；可套用時回傳 None。"""
    if len({(r["校對結果"], r["校對者"], r["校對時間"]) for r in rows}) > 1:
        return "同一證據填了不同的校對結果"
    row = rows[0]
    if evidence is None:
        return "快照沒有這筆證據"
    if row["校對結果"] not in ("confirmed", "rejected"):
        return f"校對結果只接受 confirmed／rejected：{row['校對結果']!r}"
    if not row["校對者"]:
        return "缺少校對者"
    if any(r["內容雜湊"] != evidence_hash(evidence) for r in rows):
        return "清單產生後證據內容已變（內容雜湊不符），請重新產生清單"
    if evidence["human_review_status"] != "unreviewed":
        return f"快照已有複核紀錄（{evidence['human_review_status']}），不覆寫"
    try:
        reviewed = parse_time(row["校對時間"])
    except ValueError as err:
        return str(err)
    if reviewed > as_of:
        return "校對時間晚於 as_of"
    if evidence["captured_at"] and reviewed < parse_time(evidence["captured_at"]):
        return f"校對時間早於證據擷取時間 {evidence['captured_at']}"
    return None


def apply_review(dataset: dict[str, Any], rows: list[dict[str, str]], *, dataset_id: str,
                 as_of: str) -> tuple[dict[str, Any], dict[str, list[tuple[str, str]]]]:
    """回傳 (新快照, {applied, rejected, ignored})；不修改輸入。"""
    as_of_time = parse_time(as_of)
    if not dataset_id.strip() or dataset_id == dataset["dataset_id"]:
        raise ValueError("必須使用新的 dataset_id。")
    if as_of_time <= parse_time(dataset["as_of"]):
        raise ValueError(f"新的 as_of 必須晚於原快照的 {dataset['as_of']}。")
    result = copy.deepcopy(dataset)
    index = {e["evidence_id"]: e for e in result["evidence"]}
    outcome: dict[str, list[tuple[str, str]]] = {"applied": [], "rejected": [], "ignored": []}
    filled: dict[str, list[dict[str, str]]] = {}
    for number, row in enumerate(rows, start=2):
        if not (row["校對結果"] or row["校對者"] or row["校對時間"]):
            continue
        if row["對象種類"] == "證據":
            filled.setdefault(row["ID"], []).append(row)
        else:
            outcome["ignored"].append((f"第 {number} 筆 {row['對象種類']} {row['ID']}",
                                       "快照沒有複核欄位，不套用；請由 B 修正資料"))
    for evidence_id, entries in filled.items():
        evidence = index.get(evidence_id)
        problem = _row_problem(evidence, entries, as_of_time)
        if problem:
            outcome["rejected"].append((evidence_id, problem))
            continue
        row = entries[0]
        evidence.update(human_review_status=row["校對結果"], reviewed_by=row["校對者"], reviewed_at=row["校對時間"])
        outcome["applied"].append((evidence_id, row["校對結果"]))
    result["dataset_id"], result["as_of"] = dataset_id, as_of
    return result, outcome


def output_error(out: Path, inputs: list[Path], force: bool) -> str | None:
    if any(same_file(out, path) for path in inputs):
        return "輸出路徑不可是輸入檔。"
    if is_official_snapshot(out):
        return "不可直接寫到正式快照 data/real/dataset.json；請先輸出候選檔。"
    if out.exists() and not force:
        return f"輸出檔已存在，未覆寫：{out}（確定要覆寫請加 --force）"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把校對結果套到候選快照（只寫複核欄位）。")
    parser.add_argument("dataset", type=Path)
    parser.add_argument("review", type=Path, help="B 填好的校對清單 CSV（UTF-8）")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--strict", action="store_true", help="任一列被拒絕就不寫檔")
    parser.add_argument("--force", action="store_true", help="允許覆寫既有的輸出檔（輸入檔除外）")
    args = parser.parse_args(argv)

    problem = output_error(args.out, [args.dataset, args.review], args.force)
    if problem:
        print(f"[失敗] {problem}", file=sys.stderr)
        return 2
    schema = load_schema()
    try:
        dataset = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
        errors = validate_dataset(dataset, schema)["errors"]
        if errors:
            raise ValueError(f"輸入快照驗證有 {len(errors)} 項錯誤：{errors[0]['message']}")
        if dataset["data_mode"] != "real":
            raise ValueError("只處理真實快照。")
        updated, outcome = apply_review(dataset, read_review(args.review), dataset_id=args.dataset_id, as_of=args.as_of)
    except UnicodeDecodeError:
        print("[失敗] 檔案不是 UTF-8；Excel 請選「CSV UTF-8（逗號分隔）」存檔。", file=sys.stderr)
        return 2
    except (OSError, ValueError) as err:
        print(f"[失敗] {err}", file=sys.stderr)
        return 2

    for label, reason in outcome["rejected"]:
        print(f"[拒絕] {label}：{reason}", file=sys.stderr)
    for label, reason in outcome["ignored"]:
        print(f"[略過] {label}：{reason}", file=sys.stderr)
    if not outcome["applied"]:
        print("沒有可套用的校對結果，未寫檔。", file=sys.stderr)
        return 1
    if args.strict and outcome["rejected"]:
        print("--strict：有列被拒絕，未寫檔。", file=sys.stderr)
        return 1
    report = validate_dataset(updated, schema)
    if report["errors"]:
        for item in report["errors"]:
            print(f"[錯誤] {item['code']} {item['path']}：{item['message']}", file=sys.stderr)
        print("驗證失敗，未寫檔。", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts = collections.Counter(result for _, result in outcome["applied"])
    print(f"已寫入 {args.out}：dataset_id={args.dataset_id}，confirmed {counts['confirmed']} 筆、"
          f"rejected {counts['rejected']} 筆，拒絕套用 {len(outcome['rejected'])} 筆；"
          f"驗證 0 錯誤、{len(report['warnings'])} 項提示。")
    if counts["rejected"]:
        print("注意：被退回的證據若仍被引用，請由 B 更換引用或修正資料。")
    print("dataset_id 已改變：採用前須重建向量索引與 Demo 快取。")
    return 3 if outcome["rejected"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
