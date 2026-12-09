"""市場情報 KPI、篩選、快照摘要、分類與公司分布及來源檢視；外部套件：streamlit。"""

from collections import Counter

import streamlit as st

from services.data_service import get_news, get_products
from ui.cards import badge_line, format_datetime, render_kpi_cards, render_share_list, section_card
from ui.common import render_page_header
from ui.dashboard import CATEGORY_LABELS, ordered_news
from ui.evidence import evidence_button
from ui.rates import render_rate_section
from ui.view_mode import show_tech_details


MARKET_DEFAULTS = {
    "market_keyword": "", "market_category": None, "market_company_ids": [],
    "market_product_ids": [], "market_date_from": None, "market_date_to": None,
}


def reset_market_filters():
    """只重設情報條件，不影響競品比較。"""
    for key, value in MARKET_DEFAULTS.items():
        st.session_state[key] = list(value) if isinstance(value, list) else value
        st.session_state.pop("_" + key, None)


def save_market_filter(key):
    st.session_state[key] = st.session_state["_" + key]


def filtered_news(dataset, *, keyword="", **filters):
    """篩選交由既有服務；關鍵字只比對回傳的標題、發布者與摘要。"""
    news = get_news(dataset, **filters)
    term = keyword.strip().casefold()
    return [item for item in news if not term or term in " ".join([
        item["title"], item["publisher"] or "", *[point["text"] for point in item["summary_points"]],
    ]).casefold()]


def sync_market_state(products):
    """建立元件與計算 KPI 前先整理篩選狀態；不存在的公司、商品或分類一律清除。"""
    companies = {item["company_id"]: item["company_name"] for item in products}
    names = {item["product_id"]: f"{item['product_name']}｜{item['product_id']}" for item in products}
    for key, value in MARKET_DEFAULTS.items():
        st.session_state.setdefault(key, list(value) if isinstance(value, list) else value)
    for key, options in (("market_company_ids", companies), ("market_product_ids", names)):
        st.session_state[key] = [value for value in st.session_state[key] if value in options]
    if st.session_state["market_category"] not in CATEGORY_LABELS:
        st.session_state["market_category"] = None
    # widget 切頁後會被清除；無底線狀態保留選取，建立元件前還原。
    for key in MARKET_DEFAULTS:
        st.session_state["_" + key] = st.session_state[key]


def render_market_filters(products):
    companies = {item["company_id"]: item["company_name"] for item in products}
    names = {item["product_id"]: f"{item['product_name']}｜{item['product_id']}" for item in products}
    advanced_keys = ("market_company_ids", "market_product_ids", "market_date_from", "market_date_to")
    advanced_active = sum(bool(st.session_state[key]) for key in advanced_keys)
    with st.container(border=True, key="market_filters"):
        keyword, category = st.columns([2, 1], vertical_alignment="bottom")
        keyword.text_input("情報關鍵字", key="_market_keyword", on_change=save_market_filter,
                           args=("market_keyword",), help="搜尋標題、發布者與既有摘要。")
        category.selectbox("新聞分類", [None, *CATEGORY_LABELS], key="_market_category",
                           placeholder="全部分類",
                           format_func=lambda value: CATEGORY_LABELS.get(value, "全部分類"),
                           on_change=save_market_filter, args=("market_category",))
        # 已套用的進階條件須讓使用者看得到，因此有值時預設展開。
        with st.expander(f"更多篩選（已套用 {advanced_active} 項）" if advanced_active else "更多篩選",
                         expanded=bool(advanced_active)):
            company, product = st.columns(2)
            company.multiselect("情報相關公司", list(companies), key="_market_company_ids",
                                format_func=companies.get, on_change=save_market_filter,
                                args=("market_company_ids",), placeholder="不限公司")
            product.multiselect("情報相關商品", list(names), key="_market_product_ids",
                                format_func=names.get, on_change=save_market_filter,
                                args=("market_product_ids",), placeholder="不限商品")
            start, end = st.columns(2)
            start.date_input("發布日期起日", value=None, key="_market_date_from",
                             on_change=save_market_filter, args=("market_date_from",))
            end.date_input("發布日期迄日", value=None, key="_market_date_to",
                           on_change=save_market_filter, args=("market_date_to",))
            st.caption("日期可留空；依快照時區篩選，包含起迄日。指定任一日期後，日期未知的情報不視為符合。"
                       "各條件取交集，同一公司或商品清單內取聯集。" if show_tech_details()
                       else "日期可留空；指定日期後，發布日期不明的情報不會列出。")
            st.button("重設情報篩選", key="market_reset", on_click=reset_market_filters)


def render_market_card(dataset, item, companies, products):
    with st.container(border=True, key=f"news_card_{item['news_id']}"):
        st.markdown(f":blue-badge[{CATEGORY_LABELS[item['category']]}] **{item['title']}**")
        st.caption(f"{item['publisher'] or '發布者待補'}｜{format_datetime(item['published_at'], '發布日期待確認')}")
        if not item["summary_points"]:
            st.info("新聞摘要待補。")
        st.markdown("\n".join(f"{position}. {point['text']}"
                              for position, point in enumerate(item["summary_points"], 1)))
        if not show_tech_details():
            # 一般模式：只列相關公司名稱與一組來源按鈕，不顯示 ID 與逐條引用。
            related = "、".join(companies.get(cid, cid) for cid in item["company_ids"])
            if related:
                st.caption(f"相關公司：{related}")
            source, link = st.columns([1, 1])
            with source:
                evidence_button(dataset, item["evidence_ids"], source_kind="news",
                                source_id=item["news_id"], label="檢視來源")
            if item["source_url"]:
                link.link_button("開啟新聞原文", item["source_url"])
            return
        with st.expander("引用與關聯"):
            for position, point in enumerate(item["summary_points"], 1):
                st.caption(f"摘要 {position} 引用：" + ("、".join(point["evidence_ids"]) or "未提供引用"))
                evidence_button(dataset, point["evidence_ids"], source_kind="news_summary",
                                source_id=f"{item['news_id']}_{position}", label=f"檢視摘要 {position} 證據")
            st.caption(f"情報 ID：{item['news_id']}")
            st.caption("相關公司：" + ("、".join(companies.get(cid, cid) for cid in item["company_ids"])
                                       or "未提供公司關聯"))
            st.write("相關商品：" + ("、".join(products.get(pid, pid) for pid in item["product_ids"])
                                     or "未提供商品關聯"))
            st.caption("情報引用：" + ("、".join(item["evidence_ids"]) or "未提供引用"))
        source, link = st.columns([1, 1])
        with source:
            evidence_button(dataset, item["evidence_ids"], source_kind="news",
                            source_id=item["news_id"], label="檢視情報來源")
        if item["source_url"]:
            link.link_button("開啟新聞來源網址", item["source_url"])
        else:
            st.caption("新聞來源網址待補；可透過證據檢視已有來源資訊。")


def render_market(dataset):
    tech = show_tech_details()
    render_page_header(dataset, "市場情報追蹤",
                       "快照中既有的情報摘要（未執行新聞分析）· 使用獨立篩選，不受競品比較條件影響" if tech
                       else "各來源的市場情報摘要 · 本頁篩選不影響競品比較庫")
    if not dataset["news"]:
        with section_card("宣告利率月異動", "market_rates"):
            st.info("本快照未收錄新聞，目前沒有市場情報。以下改列宣告利率月異動（由快照數值計算，不是新聞，也未經 AI 分析）。"
                    if tech else "目前沒有市場情報，以下改列各商品宣告利率的月變化。")
            render_rate_section(dataset, key="market_rate")
        return
    products = get_products(dataset)
    sync_market_state(products)
    start, end = st.session_state["market_date_from"], st.session_state["market_date_to"]
    date_invalid = bool(start and end and start > end)
    news = [] if date_invalid else filtered_news(
        dataset, keyword=st.session_state["market_keyword"], category=st.session_state["market_category"],
        company_ids=st.session_state["market_company_ids"] or None,
        product_ids=st.session_state["market_product_ids"] or None, date_from=start, date_to=end,
    )
    companies = {item["company_id"]: item["company_name"] for item in products}
    render_market_kpis(dataset, news, companies)
    render_market_filters(products)
    if date_invalid:
        st.warning("發布日期起日不可晚於迄日，請調整日期範圍。")
        return
    summary = f"符合條件：{len(news)} 則｜資料基準：{format_datetime(dataset['as_of'])}"
    if not news:
        st.caption(summary)
        st.info("沒有符合條件的市場情報；請調整或重設情報篩選。")
        return
    names = {item["product_id"]: f"{item['product_name']}（{item['product_id']}）" for item in products}
    dated, undated = ordered_news(news)
    with st.container(key="grid_market"):
        news_col, side_col = st.columns([2, 1])
    with news_col:
        if dated:
            with section_card("市場情報", "market_news", summary):
                for item in dated:
                    render_market_card(dataset, item, companies, names)
        if undated:
            with section_card("發布日期待確認", "market_undated", None if dated else summary):
                for item in undated:
                    render_market_card(dataset, item, companies, names)
    with side_col:
        with section_card("分類分布", "market_categories", "符合條件情報的分類則數"):
            render_share_list(Counter(CATEGORY_LABELS[item["category"]] for item in news).most_common())
        with section_card("相關公司", "market_companies", "情報提及次數（一則可關聯多家）"):
            mentions = Counter(companies.get(cid, cid) for item in news for cid in item["company_ids"])
            if mentions:
                render_share_list(mentions.most_common(6))
            else:
                st.caption("符合條件的情報未提供公司關聯。")


def render_market_kpis(dataset, news, companies):
    """KPI 依目前篩選結果計算；小圖只用原生進度條與標籤（本頁不放圖表）。"""
    total = len(get_news(dataset))
    categories = Counter(item["category"] for item in news)
    mentioned = {cid for item in news for cid in item["company_ids"]}
    undated = sum(item["published_at"] is None for item in news)
    render_kpi_cards([
        ("符合條件情報", len(news), "newspaper", f"{len(news)} / {total} 則符合篩選",
         lambda: st.progress(len(news) / total if total else 0.0)),
        ("情報分類", len(categories), "category", "符合條件情報涵蓋的分類",
         lambda: st.markdown(badge_line([(f"{CATEGORY_LABELS[key]} {count}", "blue")
                                         for key, count in categories.most_common()]) or ":gray-badge[無]")),
        ("相關公司", len(mentioned), "account_balance", f"共 {len(companies)} 家公司中被提及",
         lambda: st.progress(len(mentioned) / len(companies) if companies else 0.0)),
        ("發布日期待確認", undated, "event_busy", "日期缺漏；指定日期篩選時不納入", None),
    ])
