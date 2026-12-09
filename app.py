"""InsurRadar 應用入口、四頁導覽與共用證據視窗；外部套件：streamlit、jsonschema（資料服務）。"""

import streamlit as st

from ui.common import load_app_dataset, render_shell, render_sidebar_filters, sync_filter_state
from ui.comparison import render_comparison
from ui.dashboard import render_dashboard
from ui.evidence import begin_evidence_run, render_requested_evidence
from ui.market import render_market
from ui.assistant import render_assistant
from ui.report import render_report_export

COMPARISON_TITLE = "競品比較庫"


def main():
    st.set_page_config(page_title="InsurRadar｜保險競品情報", page_icon="📡", layout="wide",
                       initial_sidebar_state="auto")
    begin_evidence_run()
    dataset, notices = load_app_dataset()
    # 先保留側邊欄位置：比較條件緊接在導覽下方，資料狀態與匯出報告在其後（側邊欄依建立順序排列）。
    filter_slot = st.sidebar.container()
    render_shell(dataset, notices)
    # 以 dict 建立導覽，側邊欄顯示「分析」群組標題；頁面與網址不變。
    page = st.navigation({"分析": [
        # 預設頁固定使用網址根目錄（/），Streamlit 會忽略其 url_path。
        st.Page(lambda: render_dashboard(dataset), title="總覽儀表板", icon=":material/dashboard:",
                default=True),
        st.Page(lambda: render_comparison(dataset), title=COMPARISON_TITLE,
                icon=":material/compare_arrows:", url_path="comparison"),
        st.Page(lambda: render_market(dataset), title="市場情報追蹤", icon=":material/insights:", url_path="market"),
        st.Page(lambda: render_assistant(dataset), title="AI 分析與 RAG 助手",
                icon=":material/psychology:", url_path="assistant"),
    ]})
    # 比較條件元件只在競品比較庫出現；其他頁由入口保留值，報告匯出仍可讀取。
    # 元件須由入口（非頁面）建立：Streamlit 切頁時會捨棄頁面元件尚未處理的輸入。
    show_filters = page.title == COMPARISON_TITLE
    sync_filter_state(dataset, widgets_rendered=show_filters)
    if show_filters:
        render_sidebar_filters(dataset, filter_slot)
    page.run()
    render_report_export(dataset)
    render_requested_evidence(dataset)


if __name__ == "__main__":
    main()
