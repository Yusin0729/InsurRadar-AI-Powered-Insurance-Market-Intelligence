"""InsurRadar LLM 智慧分析服務與驗證模組。

主要用途與功能：
1. 讀取商品、當月宣告利率、新聞與證據等結構化資料，組裝為 LLM 輸入上下文。
2. 透過 Google GenAI 官方 SDK 呼叫 Gemini 模型，取得結構化 JSON 分析。
3. 嚴格驗證 AI 產出之商品 ID、證據 ID、必要欄位與數值一致性，防範幻覺：
   - 宣告利率依商品與月份核對（沒寫月份則對最新月）、利差以實際利率相減核對。
   - 引用只能來自本次實際送出的證據，且證據須與觀察的商品有關聯。
   - 禁用字詞與數值出處規則見 services/answer_checks.py；只缺「非保證」註記時由程式補上。
4. 強制約束生成狀態（generation_mode='llm', conclusion_review_status='unreviewed'）。

外部套件：
- google.genai: Google 官方 Gemini API SDK，用於呼叫模型與設定結構化輸出。
- pydantic: 用於定義 Gemini 結構化輸出 Schema。
- dotenv: 讀取本機環境變數（.env）。
- streamlit: 讀取本機 secrets 及管理前台快取狀態。
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from services.answer_checks import (
    RATE_NOTE, build_source, declared_rate_issues, ensure_rate_note, forbidden_issues, guarantee_issues,
    has_rate_note, meaning_issues, number_issues,
)
from services.c_rerank import product_aliases
from services.gemini_retry import ANALYSIS_TIMEOUT, friendly_message, make_client, with_retry

# 嘗試載入 .env 檔案
load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROMPT_PATH = PROJECT_ROOT / "prompts" / "analysis.txt"
# 新申請的免費金鑰已不能用 gemini-2.5-flash（回 404）；2026-11 實測可用。GEMINI_MODEL 仍可覆寫。
DEFAULT_MODEL = "gemini-3.5-flash-lite"

MAX_EVIDENCE = 80              # 送給模型的證據總上限
MAX_PDF_PARAGRAPHS = 4         # 每個商品最多送幾段未被結構化資料引用的 PDF 自動切段
MAX_NEWS = 6
_PDF_PARAGRAPH_ID = re.compile(r"^doc_.+_p\d{3}_\d{3}$")
_PDF_KEYWORDS = ("宣告利率", "增值回饋分享金", "投保年齡", "繳費年期", "最低投保", "解約金", "保證")


class InsightSchema(BaseModel):
    """Gemini 結構化輸出：單則觀察。觀察 ID 與複核狀態一律由系統產生，不由模型提供。"""
    title: str = Field(description="20 字以內的觀察標題")
    statement: str = Field(description="80-200 字的觀察陳述")
    product_ids: list[str] = Field(description="關聯商品 ID，只能取自允許清單")
    evidence_ids: list[str] = Field(description="支持陳述的證據 ID，只能取自允許清單，且須與商品相關")


class LLMConfigError(ValueError):
    """LLM 設定錯誤（如未提供 API Key 或模型設定無效）。"""


class LLMAPIError(RuntimeError):
    """Gemini API 呼叫失敗（網路逾時、配額不足或模型異常）。"""


class LLMValidationError(ValueError):
    """LLM 輸出無法解析為有效 JSON 或不符合結構定義。"""


def get_gemini_config() -> dict[str, str | None]:
    """取得 Gemini API 設定，優先順序：環境變數 > Streamlit Secrets。"""
    api_key = os.getenv("GEMINI_API_KEY")
    model = os.getenv("GEMINI_MODEL")
    if not api_key or not model:
        try:
            import streamlit as st
            api_key = api_key or st.secrets.get("GEMINI_API_KEY")
            model = model or st.secrets.get("GEMINI_MODEL")
        except Exception:
            pass
    return {"api_key": api_key, "model": model or DEFAULT_MODEL}


def load_analysis_prompt() -> str:
    """載入獨立的 AI 分析 Prompt 範本。"""
    if not PROMPT_PATH.exists():
        raise FileNotFoundError(f"找不到 Prompt 範本檔案：{PROMPT_PATH}")
    with PROMPT_PATH.open("r", encoding="utf-8") as f:
        return f.read()


def select_evidence(dataset: dict[str, Any], product_ids: set[str], news: list[dict]) -> list[dict[str, Any]]:
    """挑選送給模型的證據：結構化資料（商品、規則、近月利率、新聞）引用者優先，再補其他相關證據。

    PDF 自動切段數量很多，每個商品只補少數與分析主題相關的段落；總數不超過 MAX_EVIDENCE。
    沒有原文的證據無法支持任何結論，不送。
    """
    usable = {e["evidence_id"]: e for e in dataset.get("evidence", [])
              if (e.get("excerpt") or "").strip()
              and (not e.get("product_ids") or product_ids & set(e["product_ids"]))}
    ordered: list[str] = []
    rates = sorted((r for r in dataset.get("rates", []) if r["product_id"] in product_ids),
                   key=lambda r: r["period_month"], reverse=True)
    for product in dataset.get("products", []):
        if product["product_id"] in product_ids:
            ordered += product.get("evidence_ids", [])
            for rule in product.get("eligibility_rules", []):
                ordered += rule.get("evidence_ids", [])
    for record in [*rates, *news]:
        ordered += record.get("evidence_ids", [])
    for item in news:
        for point in item.get("summary_points", []):
            ordered += point.get("evidence_ids", [])
    ordered += [eid for eid in usable if not _PDF_PARAGRAPH_ID.match(eid)]
    for pid in sorted(product_ids):
        paragraphs = [(sum(word in e["excerpt"] for word in _PDF_KEYWORDS), eid) for eid, e in usable.items()
                      if _PDF_PARAGRAPH_ID.match(eid) and pid in (e.get("product_ids") or [])]
        paragraphs = sorted((item for item in paragraphs if item[0]), key=lambda item: (-item[0], item[1]))
        ordered += [eid for _, eid in paragraphs[:MAX_PDF_PARAGRAPHS]]
    return [usable[eid] for eid in dict.fromkeys(ordered) if eid in usable][:MAX_EVIDENCE]


def prepare_analysis_context(dataset: dict[str, Any], *, product_ids: list[str] | None = None) -> dict[str, Any]:
    """自資料集提取事實資料，格式化為簡潔結構化文字與供驗證使用的查找表。"""
    all_products = dataset.get("products", [])
    if product_ids:
        target_product_ids = set(product_ids)
        products = [p for p in all_products if p["product_id"] in target_product_ids]
    else:
        products = all_products
        target_product_ids = {p["product_id"] for p in products}

    # 允許清單必須與實際送出的內容一致
    valid_product_ids = {p["product_id"] for p in products}
    news = [n for n in dataset.get("news", [])
            if not product_ids or not n.get("product_ids") or target_product_ids & set(n["product_ids"])][:MAX_NEWS]
    evidence = select_evidence(dataset, target_product_ids, news)
    valid_evidence_ids = {e["evidence_id"] for e in evidence}

    def cited(ids: list[str] | None) -> str:
        return ", ".join(eid for eid in ids or [] if eid in valid_evidence_ids) or "無"

    # 1. 商品規格文字
    products_lines = []
    for p in products:
        rules_str = "；".join(
            f"{r['payment_term_years']}年期(投保年齡:{r['min_issue_age']}~{r['max_issue_age']}歲, 條件:{r.get('conditions') or '無'})"
            for r in p.get("eligibility_rules", [])
        )
        products_lines.append(
            f"- [{p['product_id']}] {p['company_name']} - {p['product_name']} "
            f"(幣別: {p['currency']}, 通路: {', '.join(p.get('channels', []))}, 規則: {rules_str})"
        )
    products_context = "\n".join(products_lines) or "無商品資料"

    # 2. 各月份利率（含歷史月份，標示每個商品的最新月）與數值檢索表
    rates_lines = []
    rates_lookup: dict[str, list[dict]] = {}  # product_id -> list of rates
    for r in dataset.get("rates", []):
        if r["product_id"] in target_product_ids and r.get("rate_type", "declared") == "declared":
            rates_lookup.setdefault(r["product_id"], []).append(r)
    for pid, records in rates_lookup.items():
        # 缺值月份不算最新月，與驗證規則一致
        latest = max((r["period_month"] for r in records if r.get("rate_percent") is not None), default=None)
        for r in sorted(records, key=lambda r: r["period_month"], reverse=True):
            rate_val = f"{r['rate_percent']}%" if r.get("rate_percent") is not None else "資料不足"
            mark = "（最新月）" if r["period_month"] == latest else ""
            rates_lines.append(
                f"- [商品:{pid}] 月份:{r['period_month']}{mark} 宣告利率:{rate_val} "
                f"(條件:{r.get('applicable_conditions') or '標準'}, 引用:{cited(r.get('evidence_ids'))})"
            )
    rates_context = "\n".join(rates_lines) or "無宣告利率資料"

    # 3. 新聞情報摘要
    news_lines = []
    for n in news:
        points = "；".join(sp["text"] for sp in n.get("summary_points", []))
        news_lines.append(
            f"- [{n['news_id']}] {n['title']} ({n.get('publisher') or '未知來源'}, {n.get('published_at') or '日期待查'}): {points}"
        )
    news_context = "\n".join(news_lines) or "無新聞情報"

    # 4. 證據原文文字
    evidence_lines = []
    for e in evidence:
        excerpt = e["excerpt"].strip().replace("\n", " ")
        # 頁碼與章節都要給模型：章節常載明欄位名稱或「假設宣告利率 X%」等性質（與 rag_service 相同）。
        location = "，".join(filter(None, [f"頁碼:{e['page']}" if e.get("page") else "",
                                           f"章節:{e['section']}" if e.get("section") else ""]))
        evidence_lines.append(
            f"- [{e['evidence_id']}] 《{e['source_title']}》 (商品:{', '.join(e.get('product_ids') or []) or '不限'}，"
            f"版本:{e.get('document_version') or '未知'}，{location or '頁碼/章節:未註明'}): {excerpt}"
        )
    evidence_context = "\n".join(evidence_lines) or "無依據原文"

    return {
        "products_context": products_context,
        "rates_context": rates_context,
        "news_context": news_context,
        "evidence_context": evidence_context,
        "valid_product_ids": sorted(valid_product_ids),
        "valid_evidence_ids": sorted(valid_evidence_ids),
        "rates_lookup": rates_lookup,
        "is_mock": dataset.get("data_mode") == "mock",
    }


def clean_json_text(text: str) -> str:
    """清理 LLM 可能夾帶的 Markdown 程式碼區塊標記。"""
    cleaned = text.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    return cleaned.strip()


def _is_id_list(value: Any) -> bool:
    """非空清單且每項皆為非空白字串；模型輸出不可信，先確認型別再查表。"""
    return isinstance(value, list) and bool(value) and all(
        isinstance(item, str) and item.strip() for item in value)


def _noted_statement(title: str, statement: str) -> str:
    """缺少非保證註記時補在陳述中；利率數值只出現在標題時，於陳述末補上。"""
    noted = ensure_rate_note(statement)
    if "宣告利率" in title and ensure_rate_note(title) != title and not has_rate_note(noted):
        noted += RATE_NOTE
    return noted


def validate_and_sanitize_insights(
    raw_json_str: str,
    dataset: dict[str, Any],
    rates_lookup: dict[str, list[dict]],
    *,
    allowed_product_ids: list[str] | None = None,
    allowed_evidence_ids: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """解析並驗證 LLM 產生的觀察列表，分開回傳合格與被拒絕之項目。

    allowed_* 為本次實際送給模型的 ID 清單；未提供時以整個快照為準。
    """
    cleaned_str = clean_json_text(raw_json_str)
    try:
        data = json.loads(cleaned_str)
    except json.JSONDecodeError as err:
        raise LLMValidationError(f"Gemini 回應內容非合法 JSON：{err}") from err

    if not isinstance(data, list):
        raise LLMValidationError(f"預期的 JSON 結構應為陣列（Array），實際為：{type(data).__name__}")

    valid_pids = {p["product_id"] for p in dataset.get("products", [])}
    evidence_products = {e["evidence_id"]: set(e.get("product_ids") or []) for e in dataset.get("evidence", [])}
    sent_pids = valid_pids if allowed_product_ids is None else set(allowed_product_ids)
    sent_eids = set(evidence_products) if allowed_evidence_ids is None else set(allowed_evidence_ids)
    aliases = product_aliases(dataset)
    product_names = [p.get("product_name") for p in dataset.get("products", [])]
    is_mock = dataset.get("data_mode") == "mock"

    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for index, item in enumerate(data, start=1):
        rejection_reasons = []

        if not isinstance(item, dict):
            rejected.append({"raw_item": item, "reasons": ["資料項並非物件 (dict)"]})
            continue

        title, statement = (value.strip() if isinstance(value, str) else ""
                            for value in (item.get("title"), item.get("statement")))
        product_ids = item.get("product_ids")
        evidence_ids = item.get("evidence_ids")

        # 1. 欄位存在與非空檢核
        if not title:
            rejection_reasons.append("缺少 title 或為空字串")
        if not statement:
            rejection_reasons.append("缺少 statement 或為空字串")

        # 2. 商品 ID 檢核
        product_ids_ok = _is_id_list(product_ids)
        if not product_ids_ok:
            rejection_reasons.append("product_ids 必須為非空的字串 ID 清單")
        else:
            invalid_pids = [pid for pid in product_ids if pid not in valid_pids]
            if invalid_pids:
                rejection_reasons.append(f"引用了不存在的商品 ID: {', '.join(invalid_pids)}")
            unsent = [pid for pid in product_ids if pid in valid_pids and pid not in sent_pids]
            if unsent:
                rejection_reasons.append(f"商品未包含於本次分析範圍: {', '.join(unsent)}")

        # 3. 證據 ID 檢核
        evidence_ids_ok = _is_id_list(evidence_ids)
        if not evidence_ids_ok:
            rejection_reasons.append("evidence_ids 必須為非空的字串 ID 清單（至少 1 個支持引用）")
        else:
            invalid_eids = [eid for eid in evidence_ids if eid not in evidence_products]
            if invalid_eids:
                rejection_reasons.append(f"引用了不存在的證據 ID: {', '.join(invalid_eids)}")
            unsent = [eid for eid in evidence_ids if eid in evidence_products and eid not in sent_eids]
            if unsent:
                rejection_reasons.append(f"引用了未送給模型的證據 ID: {', '.join(unsent)}")
            if product_ids_ok:  # 沒有商品關聯的證據（市場通則）不受限
                unrelated = [eid for eid in evidence_ids
                             if evidence_products.get(eid) and evidence_products[eid].isdisjoint(product_ids)]
                if unrelated:
                    rejection_reasons.append(f"證據與觀察的商品沒有關聯: {', '.join(unrelated)}")

        # 4. 數值與用語檢驗（標題與陳述一併檢查）
        if title and statement:
            full_text = f"{title}\n{statement}"
            if product_ids_ok and evidence_ids_ok:
                source = build_source(dataset, evidence_ids, product_ids)
                rejection_reasons.extend(declared_rate_issues(full_text, product_ids, rates_lookup, source, aliases))
                numbers = number_issues(full_text, source, skip_percent=True)
                if numbers:
                    rejection_reasons.append("陳述中的" + "、".join(numbers) + "未出現在引用證據或商品資料")
                rejection_reasons.extend(f"陳述{issue}" for issue in meaning_issues(full_text, dataset, evidence_ids))
            terms = forbidden_issues(full_text, product_names)
            if terms:
                rejection_reasons.append("使用禁用字詞：" + "、".join(terms))
            rejection_reasons.extend(guarantee_issues(full_text))

        if rejection_reasons:
            rejected.append({"raw_item": item, "reasons": rejection_reasons})
            continue

        # 5. 合格項目正規化與嚴格審查狀態賦予
        # ID 一律由系統依序產生：模型可能回傳重複或非字串 ID，會使畫面元件 key 衝突。
        insight_id = f"llm_insight_{index:03d}"

        sanitized_insight = {
            "insight_id": insight_id,
            "is_mock": is_mock,
            "title": title,
            "statement": _noted_statement(title, statement),
            "product_ids": list(dict.fromkeys(product_ids)),
            "evidence_ids": list(dict.fromkeys(evidence_ids)),
            "generation_mode": "llm",
            "conclusion_review_status": "unreviewed",
            "conclusion_reviewed_by": None,
            "conclusion_reviewed_at": None,
        }
        accepted.append(sanitized_insight)

    return accepted, rejected


def call_gemini_api(
    prompt: str,
    *,
    api_key: str,
    model: str = DEFAULT_MODEL,
    client: Any = None,
) -> str:
    """呼叫 Gemini API 並取得純文字回應。"""
    if not api_key:
        raise LLMConfigError("未提供 GEMINI_API_KEY，無法呼叫 Gemini API。")

    if client is None:
        try:
            client = make_client(api_key, ANALYSIS_TIMEOUT)
        except Exception as err:
            raise LLMConfigError(f"初始化 Google GenAI Client 失敗：{err}") from err

    try:
        from google.genai import types
        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=list[InsightSchema],
            temperature=0.15,
        )
        # 503 忙碌、429 額度等暫時性錯誤短暫重試（services/gemini_retry.py）
        response = with_retry(lambda: client.models.generate_content(
            model=model,
            contents=prompt,
            config=config,
        ))
        if not response or not response.text:
            raise LLMAPIError("Gemini API 未回傳有效文字內容。")
        return response.text
    except Exception as err:
        if isinstance(err, (LLMConfigError, LLMAPIError)):
            raise
        # 忙碌與斷線回中文提示；其他錯誤保留原訊息
        raise LLMAPIError(friendly_message(err, "Gemini API 呼叫過程中發生錯誤：")) from err


def run_ai_analysis(
    dataset: dict[str, Any],
    *,
    product_ids: list[str] | None = None,
    api_key: str | None = None,
    model: str | None = None,
    client: Any = None,
    mock_response: str | None = None,
) -> dict[str, Any]:
    """執行完整 AI 分析管線。

    支援提供 mock_response 供測試使用，避免無謂消耗實際 API 額度。
    """
    config = get_gemini_config()
    effective_api_key = api_key or config["api_key"]
    effective_model = model or config["model"] or DEFAULT_MODEL

    # 1. 檢查資料是否充足
    if not dataset.get("products") or not dataset.get("evidence"):
        return {
            "status": "insufficient_data",
            "insights": [],
            "rejected_insights": [],
            "error_message": "資料集中無商品或證據資料，無法進行 AI 分析。",
            "model": effective_model,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    # 2. 組裝上下文
    context = prepare_analysis_context(dataset, product_ids=product_ids)
    raw_prompt = load_analysis_prompt()
    filled_prompt = raw_prompt.format(
        products_context=context["products_context"],
        rates_context=context["rates_context"],
        news_context=context["news_context"],
        evidence_context=context["evidence_context"],
        valid_product_ids=", ".join(context["valid_product_ids"]),
        valid_evidence_ids=", ".join(context["valid_evidence_ids"]),
    )

    # 3. 呼叫 API 或使用 Mock 回應
    if mock_response is not None:
        raw_output = mock_response
    else:
        if not effective_api_key:
            return {
                "status": "error",
                "insights": [],
                "rejected_insights": [],
                "error_message": "尚未設定 GEMINI_API_KEY。請於系統環境變數或 .streamlit/secrets.toml 中設定金鑰後重試。",
                "model": effective_model,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        try:
            raw_output = call_gemini_api(
                filled_prompt,
                api_key=effective_api_key,
                model=effective_model,
                client=client,
            )
        except Exception as err:
            return {
                "status": "error",
                "insights": [],
                "rejected_insights": [],
                "error_message": f"AI 分析呼叫失敗：{err}",
                "model": effective_model,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }

    # 4. 驗證與過濾
    try:
        accepted, rejected = validate_and_sanitize_insights(
            raw_output,
            dataset=dataset,
            rates_lookup=context["rates_lookup"],
            allowed_product_ids=context["valid_product_ids"],
            allowed_evidence_ids=context["valid_evidence_ids"],
        )
    except LLMValidationError as err:
        return {
            "status": "error",
            "insights": [],
            "rejected_insights": [],
            "error_message": f"分析結果格式驗證失敗：{err}",
            "model": effective_model,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    if not accepted and rejected:
        return {
            "status": "error",
            "insights": [],
            "rejected_insights": rejected,
            "error_message": f"模型產生的所有觀察均因不符合驗證規範而遭剔除（共 {len(rejected)} 項遭拒）。",
            "model": effective_model,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    return {
        "status": "success",
        "insights": accepted,
        "rejected_insights": rejected,
        "error_message": None,
        "model": effective_model,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "is_mock_data": context["is_mock"],
    }
