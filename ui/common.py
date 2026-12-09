"""共用資料載入、側邊欄與篩選狀態；外部套件：streamlit。"""

from collections import Counter
from datetime import datetime
from pathlib import Path
import re

import streamlit as st

from services.data_service import (
    DatasetLoadError, get_declared_rates, get_products, load_dataset, resolve_dataset_path,
)
from services.c_integration import get_dataset_path
from ui.evidence import close_evidence_dialog
from ui.snapshot import load_snapshot
from ui.view_mode import TECH_DETAILS_KEY, init_view_mode, show_tech_details


FILTER_DEFAULTS = {
    "filter_company_ids": [],
    "filter_payment_term_years": None,
    "filter_issue_age_enabled": False,
    "filter_issue_age": 30,
    "filter_keyword": "",
    "filter_period_month": None,
}

# 待補／複核分類代碼的中文名稱；未知代碼原樣顯示，不漏計。
NOTICE_LABELS = {
    "evidence_incomplete": "證據欄位待補（來源日期、版本、頁碼等）",
    "rate_provenance_incomplete": "利率生效起日或來源證據待補",
    "rate_missing_value": "宣告利率數值缺漏",
    "eligibility_incomplete": "投保年齡資料不足",
    "product_without_evidence": "商品來源證據待補",
    "news_date_missing": "新聞發布日期缺漏",
    "insight_evidence_incomplete": "觀察引用的證據不完整",
    "conclusion_unreviewed": "觀察結論尚未人工複核",
}

# 原生 st.logo 會顯示於導覽上方；SVG 僅包含固定品牌圖文，不載入外部素材。
SIDEBAR_BRAND = """<svg xmlns="http://www.w3.org/2000/svg" width="238" height="56" viewBox="0 0 238 56">
<title>InsurRadar — Insurance Intelligence</title>
<g transform="translate(23 28)" fill="none" stroke="#42CB83" stroke-width="1.6">
<circle r="19"/><circle r="12" opacity=".65"/><circle r="5" opacity=".5"/>
<path d="M0 0 14-14M-19 0H19M0-19V19" opacity=".7"/>
<circle cx="9" cy="-9" r="2.8" fill="#42CB83" stroke="none"/>
</g>
<text x="54" y="27" fill="#F2FAF5" font-family="Arial, sans-serif" font-size="25" font-weight="700">InsurRadar</text>
<text x="55" y="45" fill="#B8D7C9" font-family="Arial, sans-serif" font-size="12">Insurance Intelligence</text>
</svg>"""


def load_app_dataset():
    """僅經由既有服務載入及驗證；檔案未變更時使用快取，錯誤時停止，不降級為其他快照。

    INSURRADAR_DATASET_PATH 有值時載入該快照，否則載入預設真實快照 data/real/dataset.json。
    網站不再內建模擬資料；快照不存在時顯示放置說明並停止。
    """
    path = get_dataset_path()
    try:
        return load_snapshot(path, load_dataset)
    except DatasetLoadError as error:
        target = resolve_dataset_path(path)
        if not target.exists():
            # 最常見的情況：尚未放入真實快照；給出放置方式，而非只顯示技術錯誤。
            st.error("資料快照無法載入：尚未放入真實資料快照，目前無法顯示內容。")
            st.markdown(f"找不到資料檔：`{target}`  \n"
                        "請將 C 組提供的整個 `data/real/` 資料夾放到專案根目錄，"
                        "或在 `.env` 設定 `INSURRADAR_DATASET_PATH` 指向快照檔後重新整理。")
        else:
            st.error("資料快照無法載入，請檢查資料檔與驗證結果。")
            st.code(str(error), language=None)
        st.stop()


def format_term(value):
    return "不限年期" if value is None else ("躉繳" if value == 0 else f"{value} 年繳費")


def reset_filters():
    """按鈕 callback 於元件建立前還原篩選與商品選取。"""
    for key, value in FILTER_DEFAULTS.items():
        st.session_state[key] = list(value) if isinstance(value, list) else value
    for key in ("selected_product_id", "_selected_product_id", "selected_evidence_ids"):
        st.session_state.pop(key, None)
    st.session_state["comparison_product_ids"] = []
    st.session_state.pop("_comparison_product_ids", None)


def summarize_notices(notices):
    """由資料服務提示文字解析「code×筆數」；回傳（分類筆數, 無法解析的原文）。"""
    counts, others = Counter(), []
    for notice in notices:
        found = re.findall(r"([a-z_]+)×([0-9]+)", notice)
        for code, number in found:
            counts[code] += int(number)
        if not found:
            others.append(notice)
    return counts, others


def render_notices(counts, others):
    """分類統計；無法解析的提示保留原文並各計一項。呼叫端負責外層容器。"""
    if counts:
        st.table([{"分類": NOTICE_LABELS.get(code, code), "筆數": number}
                  for code, number in counts.most_common()], hide_index=True)
        st.caption("依資料驗證結果逐筆統計；待補欄位保留空白，不填猜測值。")
    for notice in others:
        st.write(notice)


def render_data_status(dataset, notices):
    """側邊欄資料狀態：Mock／真實標籤與資料基準；待補統計等內部資訊只在技術細節模式顯示。"""
    init_view_mode()
    counts, others = summarize_notices(notices)
    total = sum(counts.values()) + len(others)
    with st.sidebar:
        if dataset["data_mode"] == "mock":
            st.badge("Mock Data／模擬資料", icon=":material/science:", color="gray")
        else:
            st.badge("真實資料", icon=":material/verified:", color="green")
        as_of = datetime.fromisoformat(dataset["as_of"]).strftime("%Y-%m-%d %H:%M")
        st.caption(f"資料基準：{as_of}")
        if show_tech_details():
            with st.expander(f"資料說明與待補提示（{total} 項）" if total else "資料說明"):
                if dataset["data_mode"] == "mock":
                    st.warning(dataset["mock_notice"])
                else:
                    st.info("目前載入真實資料快照；資料完整性不代表已人工確認結論。")
                st.caption(f"資料集：{dataset['dataset_id']}")
                render_notices(counts, others)
        else:
            with st.expander("關於這份資料"):
                if dataset["data_mode"] == "mock":
                    st.warning(dataset["mock_notice"])
                else:
                    st.info("資料來自各公司公開文件；結論仍須人工確認。")
        st.toggle("顯示技術細節", key=TECH_DETAILS_KEY,
                  help="顯示資料 ID、引用檢查流程與待補統計，供查核與除錯使用。")


def render_page_header(dataset, title, subtitle):
    """各頁統一頁首：標題 + 一行副標；Mock 模式在副標尾端加標籤，確保每頁可見。"""
    st.title(title)
    badge = "　:gray-badge[Mock Data／模擬資料]" if dataset["data_mode"] == "mock" else ""
    st.caption(subtitle + badge)


def render_shell(dataset, notices):
    """所有主頁共用的品牌、資料狀態與快照切換時的狀態重設。"""
    st.html(Path(__file__).with_name("styles.css"))
    st.logo(SIDEBAR_BRAND, size="large", icon_image=":material/radar:")
    if st.session_state.get("active_dataset_id") != dataset["dataset_id"]:
        reset_filters()
        close_evidence_dialog()
        st.session_state.pop("rag_chat_messages", None)
        st.session_state.pop("gemini_dashboard_analysis", None)
        st.session_state.pop("report_prepared", None)
        # 1D 狀態只在快照變更時失效；一般切頁及開關彈窗均保留。
        for key in list(st.session_state):
            if key.startswith(("market_", "_market_", "assistant_", "_assistant_", "comparison_rate_")):
                st.session_state.pop(key, None)
        st.session_state["active_dataset_id"] = dataset["dataset_id"]
    render_data_status(dataset, notices)


def filter_options(dataset):
    products = get_products(dataset)
    companies = {item["company_id"]: item["company_name"] for item in products}
    terms = sorted({rule["payment_term_years"] for item in products for rule in item["eligibility_rules"]})
    months = sorted({item["period_month"] for item in get_declared_rates(dataset)}, reverse=True)
    return companies, terms, months


def sync_filter_state(dataset, *, widgets_rendered):
    """每頁建立元件前呼叫：保留或還原篩選值，並備份最新值。

    filter_* 同時是元件 key，元件未渲染時 Streamlit 會清除；其他頁重新指派可
    避免清除，_filter_store（不屬於任何元件）則作為中斷或 fragment 重跑時的備援。
    回到競品比較庫的第一次執行也須指派，否則瀏覽器新建的元件會顯示預設值；
    之後不再指派，避免蓋掉使用者正在輸入的內容。
    變更都會先經過本函式備份，因此只在 key 不存在時還原，不會覆蓋使用者剛輸入
    或「重設篩選」寫入的值。
    """
    companies, terms, months = filter_options(dataset)
    store = st.session_state.get("_filter_store", {})
    for key, value in FILTER_DEFAULTS.items():
        if key not in st.session_state:
            value = store.get(key, value)
            st.session_state[key] = list(value) if isinstance(value, list) else value
    st.session_state["filter_company_ids"] = [
        value for value in st.session_state["filter_company_ids"] if value in companies
    ]
    if st.session_state["filter_payment_term_years"] not in terms:
        st.session_state["filter_payment_term_years"] = None
    if st.session_state["filter_period_month"] not in months:
        st.session_state["filter_period_month"] = months[0] if months else None
    values = {key: st.session_state[key] for key in FILTER_DEFAULTS}
    st.session_state["_filter_store"] = values
    if not widgets_rendered or not st.session_state.get("_filter_widgets_active"):
        for key, value in values.items():
            if widgets_rendered:
                # 他頁（如預設首頁總覽）指派的是一般狀態；先刪除再於元件建立的同一輪指派，
                # 否則元件日後被清除時，舊的一般狀態會重新浮現並蓋掉備份還原。
                del st.session_state[key]
            st.session_state[key] = value
    if not widgets_rendered:
        st.session_state["_filter_widgets_active"] = False


def render_sidebar_filters(dataset, slot=None):
    """只在競品比較庫由入口呼叫；狀態已由 sync_filter_state 準備。

    slot 為入口預先建立的側邊欄容器，讓比較條件排在導覽正下方、資料狀態之前。
    """
    companies, terms, months = filter_options(dataset)
    with (slot or st.sidebar).expander("比較條件", expanded=True):
        st.caption("篩選只影響競品比較庫與報告匯出，切換頁面後仍保留。")
        st.multiselect("保險公司", list(companies), format_func=companies.get,
                       key="filter_company_ids", placeholder="不限公司（可複選）",
                       help="未選公司表示不限公司。")
        st.selectbox("繳費年期", [None, *terms], format_func=format_term,
                     key="filter_payment_term_years", placeholder="不限年期")
        st.checkbox("啟用投保年齡篩選", key="filter_issue_age_enabled")
        st.number_input("投保年齡（歲）", min_value=0, step=1,
                        key="filter_issue_age", disabled=not st.session_state["filter_issue_age_enabled"])
        st.text_input("商品名稱關鍵字", key="filter_keyword",
                      help="可搜尋商品名稱、保險公司、保障特色與銷售通路。")
        st.selectbox("宣告利率月份", months or [None], key="filter_period_month",
                     format_func=lambda value: value or "無月份資料", placeholder="無月份資料",
                     disabled=not months)
        st.button("重設篩選", on_click=reset_filters, width="stretch")
        st.caption("僅供初步篩選，實際承保條件請以商品文件為準。")
    st.session_state["_filter_widgets_active"] = True


def get_filtered_products(dataset):
    """所有商品條件由 1A 服務處理，不在 UI 重寫篩選規則。"""
    return get_products(
        dataset,
        company_ids=st.session_state["filter_company_ids"] or None,
        payment_term_years=st.session_state["filter_payment_term_years"],
        issue_age=(st.session_state["filter_issue_age"]
                   if st.session_state["filter_issue_age_enabled"] else None),
        keyword=st.session_state["filter_keyword"],
    )
