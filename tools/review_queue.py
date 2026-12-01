"""人工校對清單：離線讀快照，列出 B 組要核對的商品、投保規則、利率與證據。

用法（在專案根目錄）：
    python -m tools.review_queue data/real/dataset.json --out data/real/processed/review/review_queue.csv `
        --summary data/real/processed/review/review_summary.json --check-date 2026-12-01

- 只讀快照，不連網、不修改快照，也不判斷原文真偽；「可能不一致」等項目是機械比對的提示。
- 核心證據（被商品、投保規則、利率、新聞、觀察引用）優先。PDF 自動切段 doc_*_pNNN_NNN 未被引用時
  只統計；加 --include-auto-segments 才逐筆列出。
- 每個對象一列，同一證據的多個問題合併，避免同一證據填出不同結果。
- B 只在「證據」列填最後三欄：校對結果（confirmed／rejected）、校對者、校對時間（含時區），
  再用 tools.apply_review 套到候選快照。其他對象快照沒有複核欄位，只供修正資料時參考。
- 內容雜湊用來確認套用時證據內容沒有變動，請勿修改。
- 輸出檔已存在時拒絕覆寫，避免蓋掉 B 已填的結果；確定要重產請加 --force。

外部套件：jsonschema（透過 services.validation）。
"""

from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from services.data_service import load_schema
from services.validation import validate_dataset

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TAIPEI = timezone(timedelta(hours=8))
REVIEW_FIELDS = ("human_review_status", "reviewed_by", "reviewed_at")
CSV_COLUMNS = ["優先級", "對象種類", "ID", "商品ID", "問題代碼", "問題", "原文片段", "來源", "頁碼",
               "被引用於", "建議動作", "快照ID", "內容雜湊", "校對結果", "校對者", "校對時間"]
KIND_ORDER = {"證據": 0, "投保規則": 1, "利率": 2, "商品": 3}
PRIORITY_NOTE = {"P0": "會造成誤解或無法核對，最先處理", "P1": "商品、投保規則與最新利率的核心資料",
                 "P2": "其他核心資料與欄位缺漏", "P3": "一般缺漏或未被引用"}
AUTO_SEGMENT = re.compile(r"doc_.+_p\d{3}_\d{3}")
FORMULA_PREFIXES = tuple("=+-@＝＋－＠")
EXCERPT_LIMIT = 300
ISSUES = {
    "source_file_missing": "快照登記的來源檔案不存在",
    "section_mismatch": "章節標題與原文說的利率項目不同",
    "rejected_but_cited": "證據已被退回但仍被引用",
    "rate_mismatch": "利率紀錄與引用證據原文不符",
    "rule_missing": "證據原文有此年期，快照未登記投保規則",
    "rule_mismatch": "投保規則的年齡與證據原文可能不一致",
    "rule_unmatched": "引用證據的原文無法自動對上年期與年齡",
    "rates_lagging": "最新宣告利率月份落後",
    "derived_text": "原文夾雜計算值或整理者註記，不是逐字引文",
    "excerpt_not_found": "同一份文件的已解析段落找不到逐字相同的原文",
    "page_mismatch": "原文所在頁碼與登記不同",
    "source_type_mixed": "來源種類與頁碼／標題不一致",
    "no_local_pdf": "PDF 證據沒有本機檔案，無法離線核對",
    "missing_fields": "欄位缺漏",
    "unreviewed": "證據未複核",
}
ACTIONS = {
    "source_file_missing": "取得原始檔放到登記路徑並核對；取得前不要填 confirmed。",
    "section_mismatch": "對照原檔確認此數字的正確項目名稱；由 B 修正章節或原文（換新快照）後再複核。",
    "rejected_but_cited": "更換引用證據或修正資料。",
    "derived_text": "改貼原文逐字內容；計算值不可確認為原文。",
    "excerpt_not_found": "開原檔核對，改貼逐字原文。",
    "page_mismatch": "核對並更正頁碼。",
    "source_type_mixed": "確認原文實際出處是 DM 或官網，分開登記。",
    "no_local_pdf": "取得原始 PDF 或開啟來源網址核對。",
    "missing_fields": "來源有寫才補，沒寫就留空。",
    "unreviewed": "對照來源確認原文後，填校對結果、校對者、校對時間。",
}


# ---------------------------------------------------------------------------
# 共用：雜湊、輸出路徑檢查與 CSV 防公式注入（apply_review 也使用）
# ---------------------------------------------------------------------------
def evidence_hash(evidence: dict[str, Any]) -> str:
    """證據內容雜湊：除了複核三欄以外的全部欄位。"""
    content = {k: v for k, v in evidence.items() if k not in REVIEW_FIELDS}
    text = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def same_file(left: Path, right: Path) -> bool:
    """大小寫、相對路徑、連結指向同一檔案都算相同。"""
    return left.resolve() == right.resolve() or (left.exists() and right.exists() and left.samefile(right))


def is_official_snapshot(path: Path) -> bool:
    """正式快照 data/real/dataset.json（任何工作副本）；校對工具一律不得寫入。"""
    tail = tuple(part.lower() for part in path.resolve().parts[-3:])
    return tail == ("data", "real", "dataset.json") or same_file(path, PROJECT_ROOT / "data" / "real" / "dataset.json")


def csv_safe(value: Any) -> str:
    """試算表會把 = + - @（含全形、前置空白或控制字元）開頭的儲存格當公式，前面加單引號。"""
    text = "" if value is None else str(value)
    if text[:1] in ("\t", "\r", "\n") or text.lstrip().startswith(FORMULA_PREFIXES):
        return "'" + text
    return text


def csv_unsafe(text: str) -> str:
    """還原 csv_safe 加上的單引號。"""
    return text[1:] if text.startswith("'") and csv_safe(text[1:]) == text else text


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", text or "").translate(str.maketrans("～：，（）％", "~:,()%"))


# ---------------------------------------------------------------------------
# 引用關係與機械比對
# ---------------------------------------------------------------------------
def rule_id(product: dict[str, Any], term: int) -> str:
    return f"{product['product_id']}#{term}年期"


def collect_citations(dataset: dict[str, Any]) -> dict[str, list[str]]:
    """證據 ID → 引用它的對象（核心引用；待追查事項不算）。"""
    cited: dict[str, list[str]] = {}

    def add(ids, label):
        for evidence_id in ids:
            labels = cited.setdefault(evidence_id, [])
            if label not in labels:
                labels.append(label)

    for product in dataset["products"]:
        add(product["evidence_ids"], f"商品 {product['product_id']}")
        for rule in product["eligibility_rules"]:
            add(rule["evidence_ids"], f"投保規則 {rule_id(product, rule['payment_term_years'])}")
    for rate in dataset["rates"]:
        add(rate["evidence_ids"], f"利率 {rate['rate_id']}")
    for news in dataset["news"]:
        add(news["evidence_ids"], f"新聞 {news['news_id']}")
    for insight in dataset["insights"]:
        add(insight["evidence_ids"], f"觀察 {insight['insight_id']}")
    return cited


_TERMS_AGES = re.compile(
    r"((?:\d+\s*年期\s*[/／、]\s*)*\d+\s*年期)[\s：:]*(?:投保年齡[\s：:]*)?"
    r"(\d+)\s*歲?\s*[~～至－-]\s*(\d+)\s*歲")


def parse_term_ages(text: str) -> list[tuple[int, int, int, str]]:
    """從原文找「N年期 a~b歲」，回傳 (年期, 最低, 最高, 原文片段)。"""
    found = []
    for match in _TERMS_AGES.finditer(text or ""):
        for term in re.findall(r"\d+", match.group(1)):
            found.append((int(term), int(match.group(2)), int(match.group(3)), match.group(0)))
    return found


def section_mismatch(evidence: dict[str, Any]) -> bool:
    """章節說的是甲利率項目，原文的百分比卻只提到乙項目（例如預定利率／增值回饋分享金）。"""
    terms = ("預定利率", "宣告利率", "增值回饋分享金")
    section, excerpt = evidence.get("section") or "", evidence.get("excerpt") or ""
    if not re.search(r"\d\s*[%％]", excerpt):
        return False
    in_section = {t for t in terms if t in section}
    in_excerpt = {t for t in terms if t in excerpt}
    return bool(in_section and in_excerpt and in_section.isdisjoint(in_excerpt))


def document_pages(dataset: dict[str, Any]) -> dict[str, dict[int, str]]:
    """以自動切段還原每份文件（local_path 或 source_url）的逐頁文字。"""
    pages: dict[str, dict[int, str]] = {}
    for evidence in dataset["evidence"]:
        if AUTO_SEGMENT.fullmatch(evidence["evidence_id"]) and evidence["page"]:
            for key in filter(None, (evidence["local_path"], evidence["source_url"])):
                document = pages.setdefault(key, {})
                document[evidence["page"]] = document.get(evidence["page"], "") + _normalize(evidence["excerpt"])
    return pages


def evidence_issues(evidence: dict[str, Any], *, cited: bool, files_root: Path,
                    pages: dict[str, dict[int, str]], gaps: str | None) -> list[tuple[str, str]]:
    """回傳 (問題代碼, 說明)。"""
    issues = []

    def add(code, detail=""):
        issues.append((code, ISSUES[code] + (f"：{detail}" if detail else "")))

    excerpt, section = evidence["excerpt"] or "", evidence["section"] or ""
    local_path, source_type = evidence["local_path"], evidence["source_type"]
    if local_path and not (files_root / local_path).is_file():
        add("source_file_missing", local_path)
    if section_mismatch(evidence):
        add("section_mismatch", f"章節「{section}」，原文「{excerpt}」")
    if cited and evidence["human_review_status"] == "rejected":
        add("rejected_but_cited")
    if not AUTO_SEGMENT.fullmatch(evidence["evidence_id"]):
        if re.search(r"計算值|非原文", section + excerpt) or re.search(
                r"[（(][^（）()]*(?:一致|對應)[^（）()]*[）)]", excerpt):
            add("derived_text")
        document = pages.get(local_path or "") or pages.get(evidence["source_url"] or "")
        if source_type == "pdf" and document:
            needle = _normalize(excerpt)
            found = sorted(page for page, text in document.items() if needle and needle in text)
            if not found:
                add("excerpt_not_found", "可能是表格、多欄排版、改寫或計算值，請開原檔核對")
            elif evidence["page"] not in found:
                add("page_mismatch", f"登記第 {evidence['page']} 頁，出現在第 {'、'.join(map(str, found))} 頁")
        elif source_type == "pdf" and not local_path:
            add("no_local_pdf")
        title = evidence["source_title"] or ""
        if source_type != "pdf" and (evidence["page"] is not None or re.search(r"DM.*[＋+].*官網", title)):
            add("source_type_mixed", f"source_type={source_type}、頁碼={evidence['page']}、標題「{title}」")
    if gaps:
        add("missing_fields", gaps)
    if evidence["human_review_status"] == "unreviewed":
        add("unreviewed")
    return issues


# ---------------------------------------------------------------------------
# 產生清單
# ---------------------------------------------------------------------------
def build_queue(dataset: dict[str, Any], report: dict[str, Any], *, files_root: Path, check_date: date,
                include_auto: bool = False) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """回傳 (清單列, 統計)；report 為 validate_dataset 的結果。"""
    evidence_index = {e["evidence_id"]: e for e in dataset["evidence"]}
    citations = collect_citations(dataset)
    pages = document_pages(dataset)
    gaps = {w["record_id"]: w["message"].split("：", 1)[-1]
            for w in report["warnings"] if w["code"] == "evidence_incomplete"}
    latest: dict[str, str] = {}
    for rate in dataset["rates"]:
        latest[rate["product_id"]] = max(latest.get(rate["product_id"], ""), rate["period_month"])
    rows: list[dict[str, str]] = []
    related: set[str] = set()  # 未被引用、但清單項目提到的證據

    def issue(code, detail=""):
        return code, ISSUES[code] + (f"：{detail}" if detail else "")

    def add(priority, kind, record_id, product_id, issues, *, evidence=None, action="", cited=""):
        text = (evidence["excerpt"] or "") if evidence else ""
        if len(text) > EXCERPT_LIMIT:
            text = text[:EXCERPT_LIMIT] + "…（略）"
        source = filter(None, (evidence["source_title"], evidence["source_url"], evidence["local_path"])) if evidence else ()
        rows.append({
            "優先級": priority, "對象種類": kind, "ID": record_id, "商品ID": product_id,
            "問題代碼": ";".join(code for code, _ in issues), "問題": "；".join(detail for _, detail in issues),
            "原文片段": text, "來源": " ｜ ".join(source),
            "頁碼": "" if not evidence or evidence["page"] is None else str(evidence["page"]),
            "被引用於": cited, "建議動作": action, "快照ID": dataset["dataset_id"],
            "內容雜湊": evidence_hash(evidence) if kind == "證據" else "",
            "校對結果": "", "校對者": "", "校對時間": ""})

    check_month = check_date.strftime("%Y-%m")
    for product in dataset["products"]:
        pid = product["product_id"]
        empty = [f for f in ("benefits", "channels", "launched_on", "evidence_ids", "eligibility_rules") if not product[f]]
        if empty:
            add("P2", "商品", pid, pid, [issue("missing_fields", "、".join(empty))],
                action="來源有寫才補，並附證據；沒寫就留空。")
        if latest.get(pid, "") < check_month:
            add("P1", "利率", f"{pid}（最新月份）", pid,
                [issue("rates_lagging", f"快照最新 {latest.get(pid, '無')}，檢查月份 {check_month}")],
                action="用 tools.scrape_rates 抓官網後由 B 校對，再放入新快照；未公布就維持原樣。")

        # 投保規則：和同商品所有證據原文比對
        stated: dict[int, list[tuple[int, int, str, str]]] = {}
        for evidence in dataset["evidence"]:
            if pid in evidence["product_ids"] and evidence["human_review_status"] != "rejected":
                for term, low, high, text in parse_term_ages(evidence["excerpt"] or ""):
                    stated.setdefault(term, []).append((low, high, text, evidence["evidence_id"]))
        registered = {r["payment_term_years"] for r in product["eligibility_rules"]}
        for term in sorted(set(stated) - registered):
            _, _, text, eid = stated[term][0]
            related.add(eid)
            add("P1", "投保規則", rule_id(product, term), pid, [issue("rule_missing", f"證據 {eid} 寫「{text}」")],
                evidence=evidence_index[eid],
                action="核對原檔與適用限制（最低／最高保額等），確認後由 B 補投保規則並引用證據。")
        for rule in product["eligibility_rules"]:
            term = rule["payment_term_years"]
            ages = (rule["min_issue_age"], rule["max_issue_age"])
            issues, shown_id = [], None
            for low, high, text, eid in stated.get(term, []):
                if (low, high) != ages:
                    issues.append(issue("rule_mismatch", f"快照 {ages[0]}~{ages[1]}，證據 {eid} 寫「{text}」"))
                    shown_id = shown_id or eid
                    related.add(eid)
            if not any(eid in rule["evidence_ids"] for *_, eid in stated.get(term, [])):
                issues.append(issue("rule_unmatched"))
            if None in ages:
                issues.append(issue("missing_fields", "投保年齡"))
            if issues:
                shown_id = shown_id or next(iter(rule["evidence_ids"]), None)
                add("P1", "投保規則", rule_id(product, term), pid, issues, evidence=evidence_index.get(shown_id),
                    action="對照原檔確認年期與年齡；以原檔為準修正。", cited="、".join(rule["evidence_ids"]))

    for rate in dataset["rates"]:
        issues = []
        period = tuple(map(int, rate["period_month"].split("-")))
        for eid in rate["evidence_ids"]:
            text = evidence_index[eid]["excerpt"] or ""
            shown = [float(v) for v in re.findall(r"宣告利率\s*(\d+(?:\.\d+)?)\s*[%％]", text)]
            months = {(int(y) + (1911 if int(y) < 1911 else 0), int(m))
                      for y, m in re.findall(r"(\d{2,4})\s*/\s*(\d{1,2})", text)}
            if rate["rate_percent"] is not None and shown and rate["rate_percent"] not in shown:
                issues.append(issue("rate_mismatch", f"{rate['rate_percent']}% 對 {eid}「{text}」"))
            if months and period not in months:
                issues.append(issue("rate_mismatch", f"{rate['period_month']} 對 {eid}「{text}」"))
        wrong = bool(issues)
        blank = [f for f in ("rate_percent", "effective_from", "evidence_ids") if rate[f] in (None, [])]
        if blank:
            issues.append(issue("missing_fields", "、".join(blank)))
        if issues:
            add("P0" if wrong else "P3", "利率", rate["rate_id"], rate["product_id"], issues,
                evidence=evidence_index[rate["evidence_ids"][0]] if rate["evidence_ids"] else None,
                action="以官網原始回應更正。" if wrong else "官網未公布就留空，不推算。",
                cited="、".join(rate["evidence_ids"]))

    latest_rate_ids = {eid for r in dataset["rates"] if r["period_month"] == latest[r["product_id"]]
                       for eid in r["evidence_ids"]}
    auto_uncited = 0
    missing_files: dict[str, list[str]] = {}
    for evidence in dataset["evidence"]:
        eid = evidence["evidence_id"]
        cited = citations.get(eid, [])
        is_uncited_auto = bool(AUTO_SEGMENT.fullmatch(eid)) and not cited and eid not in related
        issues = evidence_issues(evidence, cited=bool(cited), files_root=files_root, pages=pages, gaps=gaps.get(eid))
        codes = {code for code, _ in issues}
        if "source_file_missing" in codes:
            missing_files.setdefault(evidence["local_path"], []).append(eid)
        if is_uncited_auto:
            auto_uncited += 1
            if not include_auto:
                continue
        if not issues or (evidence["human_review_status"] != "unreviewed" and codes <= {"missing_fields"}):
            continue  # 已複核且只剩合法缺值者不列
        if is_uncited_auto:
            priority = "P3"
        elif codes & {"source_file_missing", "section_mismatch", "rejected_but_cited"}:
            priority = "P0"
        elif (eid in latest_rate_ids or eid in related
              or any(c.startswith(("商品", "投保規則", "新聞", "觀察")) for c in cited)):
            priority = "P1"
        else:
            priority = "P2" if cited else "P3"
        add(priority, "證據", eid, ";".join(evidence["product_ids"]), issues, evidence=evidence,
            action=" ".join(ACTIONS[code] for code, _ in issues),
            cited="、".join(cited) or ("未被引用（清單項目相關）" if eid in related else "未被引用"))

    rows.sort(key=lambda r: (r["優先級"], KIND_ORDER[r["對象種類"]], r["商品ID"], r["ID"]))
    count = collections.Counter
    summary = {
        "dataset_id": dataset["dataset_id"], "as_of": dataset["as_of"], "check_date": check_date.isoformat(),
        "rows": len(rows),
        "by_priority": dict(sorted(count(r["優先級"] for r in rows).items())),
        "by_kind": dict(count(r["對象種類"] for r in rows)),
        "by_priority_kind": dict(sorted(count(f"{r['優先級']} {r['對象種類']}" for r in rows).items())),
        "by_issue": dict(count(code for r in rows for code in r["問題代碼"].split(";")).most_common()),
        "evidence_total": len(dataset["evidence"]),
        "evidence_core": sum(eid in citations for eid in evidence_index),
        "evidence_review_status": dict(count(e["human_review_status"] for e in dataset["evidence"])),
        "auto_segments_uncited": auto_uncited, "auto_segments_listed": include_auto,
        "latest_rate_month": latest, "missing_files": missing_files,
        "priority_note": PRIORITY_NOTE, "issue_note": ISSUES,
    }
    return rows, summary


def write_csv(rows: list[dict[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows({key: csv_safe(value) for key, value in row.items()} for row in rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="產生給 B 組的人工校對清單（離線、只讀快照）。")
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="輸出 CSV")
    parser.add_argument("--summary", type=Path, help="另存統計 JSON")
    parser.add_argument("--check-date", type=date.fromisoformat, help="檢查利率是否落後的日期，預設今天（台北）")
    parser.add_argument("--files-root", type=Path, default=PROJECT_ROOT, help="local_path 的根目錄，預設專案根目錄")
    parser.add_argument("--include-auto-segments", action="store_true", help="逐筆列出未被引用的 PDF 自動切段")
    parser.add_argument("--force", action="store_true", help="允許覆寫既有輸出（會蓋掉已填的校對結果）")
    args = parser.parse_args(argv)

    outputs = [path for path in (args.out, args.summary) if path]
    if (any(same_file(path, args.dataset) for path in outputs)
            or (len(outputs) == 2 and same_file(*outputs))):
        print("[失敗] 輸出路徑不可互相重複，也不可是輸入快照。", file=sys.stderr)
        return 2
    if any(is_official_snapshot(path) for path in outputs):
        print("[失敗] 不可寫到正式快照 data/real/dataset.json。", file=sys.stderr)
        return 2
    existing = [str(path) for path in outputs if path.exists()]
    if existing and not args.force:
        print(f"[失敗] 輸出檔已存在，未覆寫（可能有已填結果）：{'、'.join(existing)}；確定要重產請加 --force。",
              file=sys.stderr)
        return 2
    try:
        dataset = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as err:
        print(f"[失敗] 無法讀取快照：{err}", file=sys.stderr)
        return 2
    report = validate_dataset(dataset, load_schema())
    if report["errors"]:
        for item in report["errors"]:
            print(f"[錯誤] {item['code']} {item['path']}：{item['message']}", file=sys.stderr)
        return 1
    rows, summary = build_queue(dataset, report, files_root=args.files_root,
                                check_date=args.check_date or datetime.now(TAIPEI).date(),
                                include_auto=args.include_auto_segments)
    write_csv(rows, args.out)
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{dataset['dataset_id']}：{len(rows)} 列 → {args.out}")
    for key, value in summary["by_priority_kind"].items():
        print(f"  {key}：{value}")
    print(f"  未被引用的 PDF 自動切段：{summary['auto_segments_uncited']} 段"
          f"（{'已列出' if args.include_auto_segments else '只統計'}）")
    for path, ids in summary["missing_files"].items():
        print(f"  檔案不存在：{path}（{'、'.join(ids)}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
