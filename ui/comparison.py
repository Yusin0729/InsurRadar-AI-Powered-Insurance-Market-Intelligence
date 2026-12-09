"""競品清單、指定月份比較與商品詳情；外部套件：streamlit。"""

from collections import Counter
import re

import streamlit as st

from services.data_service import (
    format_benefits, get_declared_rates, get_products, get_rate_changes, is_acceptance_unconfirmed,
)
from ui.cards import badge_line, render_kpi_cards, section_card
from ui.common import format_term, get_filtered_products, render_page_header
from ui.evidence import evidence_button
from ui.rates import format_points, format_rate, product_labels, rate_period_count, render_rate_section
from ui.view_mode import show_tech_details


def display_text(value):
    return "資料待補" if value is None or value == "" else str(value)


def format_rule(rule):
    minimum = display_text(rule["min_issue_age"])
    maximum = display_text(rule["max_issue_age"])
    return f"{format_term(rule['payment_term_years'])}：{minimum}～{maximum} 歲"


def product_rows(products):
    return [{
        "商品 ID": item["product_id"], "保險公司": item["company_name"],
        "商品名稱": item["product_name"], "幣別": item["currency"],
        "繳費年期與投保年齡": "；".join(
            format_rule(rule) + ("（未確認受理）" if is_acceptance_unconfirmed(rule) else "")
            for rule in item["eligibility_rules"]) or "資料待補",
        "保障特色": format_benefits(item) or "資料待補",
        "通路": "；".join(item["channels"]) or "資料待補",
        "商品證據 ID": "、".join(item["evidence_ids"]) or "資料待補",
    } for item in products]


def comparison_rows(products, rates, period_month):
    """每一適用條件獨立一列，不合併利率、不推測條件或進行排名。"""
    rows = []
    for product in products:
        product_rates = [rate for rate in rates if rate["product_id"] == product["product_id"]
                         and rate["period_month"] == period_month]
        for rate in product_rates or [None]:
            value = rate["rate_percent"] if rate else None
            rows.append({
                "商品 ID": product["product_id"], "保險公司": product["company_name"],
                "商品名稱": product["product_name"], "幣別": product["currency"],
                "宣告利率月份": period_month or "無月份資料",
                "宣告利率": format_rate(value),
                "資料狀態": ("有數值，須核對適用條件" if value is not None else
                         ("該月份利率數值缺漏" if rate else "該月份無利率紀錄")),
                "適用條件": display_text(rate["applicable_conditions"]) if rate else "資料待補",
                "生效起日": display_text(rate["effective_from"]) if rate else "資料待補",
                "生效迄日": display_text(rate["effective_to"]) if rate else "資料待補",
                "利率紀錄 ID": rate["rate_id"] if rate else "無紀錄",
                "利率證據 ID": "、".join(rate["evidence_ids"]) if rate and rate["evidence_ids"] else "資料待補",
            })
    return rows


def escape_markdown(text):
    """st.table 會解析 Markdown；來源文字一律原樣顯示。"""
    return re.sub(r"([\\`*_~$\[\]<>#|:])", r"\\\1", text)


def numbered_lines(values):
    """多筆時編號換行；同一商品各列的編號互相對應。"""
    values = [escape_markdown(value) for value in values]
    if len(values) > 1:
        values = [f"（{number}）{value}" for number, value in enumerate(values, 1)]
    return "  \n".join(values) or "資料待補"


def side_by_side(products, rates, changes, period_month):
    """項目為列、商品名稱為欄；多筆年期或適用條件逐條列出，不合併。"""
    labels = product_labels(products)
    by_rate = {item["to_rate_id"]: item for item in changes}

    def difference(rate):
        if rate["rate_percent"] is None:
            return "資料不足"
        change = by_rate.get(rate["rate_id"])
        return format_points(change["change_points"]) if change else "無法比較（上月無相同條件的數值）"

    def effective_period(rate):
        if not rate["effective_from"] and not rate["effective_to"]:
            return "資料待補"
        return f"{display_text(rate['effective_from'])} ～ {display_text(rate['effective_to'])}"

    columns = {}
    for product in products:
        records = [rate for rate in rates if rate["product_id"] == product["product_id"]
                   and rate["period_month"] == period_month]
        columns[escape_markdown(labels[product["product_id"]])] = {
            "保險公司": escape_markdown(product["company_name"]),
            "幣別": product["currency"],
            "繳費年期與投保年齡": numbered_lines([
                format_rule(rule) + (f"；{rule['conditions']}" if rule["conditions"] else "")
                for rule in product["eligibility_rules"]]),
            f"宣告利率（{period_month or '無月份資料'}）": numbered_lines(
                [format_rate(rate["rate_percent"]) for rate in records]) if records else "該月份無利率紀錄",
            "與上月差": numbered_lines([difference(rate) for rate in records]) if records else "資料不足",
            "利率適用條件": numbered_lines([display_text(rate["applicable_conditions"]) for rate in records]),
            "利率生效期間": numbered_lines([effective_period(rate) for rate in records]),
            "保障特色": escape_markdown(format_benefits(product)) or "資料待補",
            "銷售通路": escape_markdown("；".join(product["channels"])) or "資料待補",
            "上市日期": display_text(product["launched_on"]),
            "停售日期": product["discontinued_on"] or "未提供（不據此推定仍在售）",
        }
    return columns


def save_selection(widget_key, state_key):
    st.session_state[state_key] = st.session_state[widget_key]


def render_rate_table(products, rates, period_month):
    """優先顯示月份、利率與條件，識別碼仍保留在表格資料中。"""
    id_columns = ["商品 ID", "利率紀錄 ID", "利率證據 ID"] if show_tech_details() else []
    st.dataframe(
        comparison_rows(products, rates, period_month), hide_index=True, width="stretch",
        column_order=["商品名稱", "宣告利率月份", "宣告利率", "適用條件", "資料狀態",
                      "生效起日", "生效迄日", "保險公司", "幣別", *id_columns],
        column_config={
            "商品名稱": st.column_config.TextColumn(width="medium"),
            "宣告利率月份": st.column_config.TextColumn(width="small"),
            "宣告利率": st.column_config.TextColumn(width="small"),
            "適用條件": st.column_config.TextColumn(width="large"),
        },
    )


def sync_selection(product_ids):
    """持久狀態只保存 ID；widget 狀態分開，避免跨頁清理造成遺失。"""
    if "selected_product_id" not in st.session_state:
        st.session_state["selected_product_id"] = product_ids[0] if product_ids else None
    if st.session_state["selected_product_id"] not in product_ids:
        st.session_state["selected_product_id"] = None
    st.session_state["comparison_product_ids"] = [
        value for value in st.session_state.get("comparison_product_ids", []) if value in product_ids
    ]
    st.session_state["_selected_product_id"] = st.session_state["selected_product_id"]
    st.session_state["_comparison_product_ids"] = st.session_state["comparison_product_ids"]
    if st.session_state["selected_product_id"] is None:
        st.session_state["selected_evidence_ids"] = []


def rate_line(rate):
    """商品詳情的單筆利率摘要；完整欄位與 ID 見並排比較分頁的明細表。"""
    period = ("" if not rate["effective_from"] and not rate["effective_to"] else
              f"｜生效 {display_text(rate['effective_from'])} ～ {display_text(rate['effective_to'])}")
    return (f"- **{format_rate(rate['rate_percent'])}**｜適用條件："
            f"{escape_markdown(display_text(rate['applicable_conditions']))}{period}")


def render_product_detail(product, rates, period_month, dataset):
    st.markdown(f"**{escape_markdown(product['product_name'])}**")
    st.caption(f"{product['company_name']}｜{product['currency']}｜上市日期：{display_text(product['launched_on'])}｜"
               f"停售日期：{product['discontinued_on'] or '未提供（不據此推定仍在售）'}")
    left, right = st.columns(2)
    left.write("**保障特色**")
    left.write(escape_markdown(format_benefits(product)) or "資料待補")
    right.write("**銷售通路**")
    right.write("；".join(product["channels"]) or "資料待補")
    st.write("**逐條投保規則**")
    rule_rows = [{
        "繳費年期": format_term(rule["payment_term_years"]),
        "投保年齡": f"{display_text(rule['min_issue_age'])}～{display_text(rule['max_issue_age'])} 歲",
        "額外條件": escape_markdown(display_text(rule["conditions"])),
    } for rule in product["eligibility_rules"]]
    if rule_rows:
        st.table(rule_rows, hide_index=True)
    else:
        st.info("投保條件資料不足。")
    related_rates = [rate for rate in rates if rate["product_id"] == product["product_id"]
                     and rate["period_month"] == period_month]
    st.write(f"**{period_month or '無月份資料'} 宣告利率**")
    # 適用條件以可換行文字完整呈現，避免表格截斷重要限制。
    st.markdown("\n".join(rate_line(rate) for rate in related_rates) if related_rates else "該月份無利率紀錄")
    evidence_ids = list(dict.fromkeys([
        *product["evidence_ids"],
        *(eid for rule in product["eligibility_rules"] for eid in rule["evidence_ids"]),
        *(eid for rate in related_rates for eid in rate["evidence_ids"]),
    ]))
    st.session_state["selected_evidence_ids"] = evidence_ids
    evidence_button(dataset, evidence_ids, source_kind="product", source_id=product["product_id"],
                    label="檢視商品與利率證據")
    if show_tech_details():
        with st.expander("識別碼與引用"):
            st.caption(f"商品 ID：{product['product_id']}")
            st.caption("關聯證據 ID：" + ("、".join(evidence_ids) or "資料待補"))
        st.caption("引用存在與模擬複核紀錄，不代表真實市場已驗證結論。" if dataset["data_mode"] == "mock"
                   else "引用存在不代表結論已經人工驗證；宣告利率非保證，可能調整。")
    elif dataset["data_mode"] == "mock":
        st.caption("模擬資料，不代表真實市場資訊。")


# 整列都是下列制式文字（沒有任何實際數值）時，改以「—」顯示並於表下說明一次。
REPEATED_PLACEHOLDERS = {"無法比較（上月無相同條件的數值）", "未提供（不據此推定仍在售）",
                         "資料待補", "資料不足", "該月份無利率紀錄"}


def collapse_repeated_rows(columns):
    """回傳（新欄位, 說明清單）；只在兩個以上商品且整列皆為制式文字時合併。

    整列同一句：說明「皆為某句」；制式文字不只一種：少數狀態註明商品名稱，其餘以「其餘」帶過，
    每個商品的狀態仍可從說明對回，不遺漏。
    """
    if len(columns) < 2:
        return columns, []
    repeated = {}
    for row in next(iter(columns.values())):
        values = {name: column[row] for name, column in columns.items()}
        if all(value in REPEATED_PLACEHOLDERS for value in values.values()):
            repeated[row] = values
    collapsed = {name: {row: ("—" if row in repeated else value) for row, value in column.items()}
                 for name, column in columns.items()}
    notes = []
    for row, values in repeated.items():
        common, _ = Counter(values.values()).most_common(1)[0]
        others = [f"{name.replace(chr(92), '')}為「{value}」" for name, value in values.items() if value != common]
        notes.append(f"{row}：皆為「{common}」" if not others
                     else f"{row}：" + "、".join(others) + f"，其餘為「{common}」")
    return collapsed, notes


def render_product_list(products, product_index, label):
    if any(is_acceptance_unconfirmed(rule) for item in products for rule in item["eligibility_rules"]):
        st.caption("標示「未確認受理」的年期依文件版本登錄，目前是否仍受理投保未確認；篩選結果不代表可投保。")
    # 欄寬以像素指定：商品名稱完整顯示；長文字欄（年期、通路）較寬，避免截斷與橫向捲動。
    st.dataframe(product_rows(products), hide_index=True, width="stretch",
                 column_order=["保險公司", "商品名稱", "幣別", "繳費年期與投保年齡", "通路"],
                 column_config={"保險公司": st.column_config.TextColumn(width=100),
                                "商品名稱": st.column_config.TextColumn(width=250),
                                "幣別": st.column_config.TextColumn(width=56),
                                "繳費年期與投保年齡": st.column_config.TextColumn(width=330),
                                "通路": st.column_config.TextColumn(width=200)})
    st.selectbox("選取商品查看詳情", list(product_index), index=None, format_func=label,
                 placeholder="請選取商品", key="_selected_product_id", on_change=save_selection,
                 args=("_selected_product_id", "selected_product_id"))


def render_selected_detail(product_index, rates, period_month, dataset):
    selected_id = st.session_state["selected_product_id"]
    if selected_id is not None:
        render_product_detail(product_index[selected_id], rates, period_month, dataset)
    else:
        st.info("請選取商品查看詳情。先前選取若不符合目前條件，會自動清除。")


def render_side_by_side(dataset, product_index, rates, period_month, label):
    product_ids = list(product_index)
    st.multiselect("選擇比較商品", product_ids, format_func=label,
                   key="_comparison_product_ids", on_change=save_selection,
                   args=("_comparison_product_ids", "comparison_product_ids"),
                   placeholder="全部符合條件商品（可指定）",
                   help="未指定時展示所有符合篩選條件的商品；指定後也套用於利率走勢與報告匯出。")
    comparison_ids = st.session_state["comparison_product_ids"] or product_ids
    compared = [product_index[value] for value in comparison_ids]
    columns, notes = collapse_repeated_rows(
        side_by_side(compared, rates, get_rate_changes(dataset, product_ids=comparison_ids), period_month))
    with st.container(key="side_by_side"):
        st.table(columns)
    if notes:
        st.caption("「—」表示所有比較商品相同：" + "；".join(notes) + "。")
    if show_tech_details():
        st.caption("欄位順序不代表排名。同一商品有多筆年期或適用條件時逐條編號，不合併；"
                   "利率仍須人工核對是否適用目前選定的年期。與上月差以百分點計，只比較相同適用條件。")
    else:
        st.caption("同一商品有多個年期或條件時逐條編號；與上月差只比較相同條件。")
    with st.expander("逐筆利率明細與 ID" if show_tech_details() else "逐筆利率明細"):
        render_rate_table(compared, rates, period_month)
    return comparison_ids


def company_badges(companies, limit=3):
    """KPI 卡內的公司商品數標籤；公司多時只列前幾家並註明其餘家數，避免撐高卡片。"""
    if not companies:
        return ":gray-badge[無]"
    shown = list(companies.items())[:limit]
    badges = [(f"{name} {count}", "green") for name, count in shown]
    if len(companies) > limit:
        badges.append((f"另 {len(companies) - limit} 家", "gray"))
    return badge_line(badges)


def render_comparison(dataset):
    render_page_header(dataset, "競品比較庫", "美元利率變動型終身壽險 · 商品條件與指定月份宣告利率")
    products = get_filtered_products(dataset)
    product_index = {item["product_id"]: item for item in products}
    product_ids = list(product_index)
    period_month = st.session_state["filter_period_month"]
    rates = get_declared_rates(dataset, product_ids=product_ids, period_month=period_month)
    sync_selection(product_ids)
    total = len(get_products(dataset))
    rated = len({rate["product_id"] for rate in rates if rate["rate_percent"] is not None})
    companies = Counter(item["company_name"] for item in products)
    # 本頁 KPI 小圖只用原生進度條與標籤，不另增圖表（利率走勢圖是本頁唯一圖表）。
    render_kpi_cards([
        ("符合條件商品", len(products), "verified_user", f"{len(products)} / {total} 項商品符合比較條件",
         lambda: st.progress(len(products) / total if total else 0.0)),
        ("保險公司", len(companies), "account_balance", "符合條件商品所屬公司",
         lambda: st.markdown(company_badges(companies))),
        ("宣告利率月份", period_month or "無月份資料", "calendar_month",
         f"{rated} / {len(products)} 項商品本月有數值",
         lambda: st.progress(rated / len(products) if products else 0.0)),
    ])
    if show_tech_details():
        st.caption("宣告利率非保證，可能調整，也不是保證報酬或 IRR；本頁不提供利率排名。")
        with st.expander("利率注意事項"):
            st.write("宣告利率非保證，可能調整，也不是保證報酬或 IRR。商品符合年期／年齡篩選，不代表該筆利率適用；"
                     "請逐筆核對月份、生效期間與適用條件。本頁不提供利率排名。")
    else:
        # 一般模式只說明一次，合併原本重複的提醒。
        st.caption("宣告利率非保證、可能調整，也不是保證報酬；符合篩選不代表該筆利率適用，請核對適用條件。")
    if not products:
        st.info("沒有符合條件的商品，請調整或重設側邊欄篩選。")
        return
    label = product_labels(products).get
    # 商品詳情內容較多（兩欄文字＋規則表），與清單上下排列，各自使用全寬。
    with section_card("商品清單", "product_list", "每條年期與年齡規則分開列出"):
        render_product_list(products, product_index, label)
    with section_card("商品詳情", "product_detail"):
        render_selected_detail(product_index, rates, period_month, dataset)
    with section_card("並排比較", "side_by_side", "項目為列、商品為欄；欄位順序不代表排名"):
        comparison_ids = render_side_by_side(dataset, product_index, rates, period_month, label)
    if rate_period_count(dataset, comparison_ids) < 2:
        # 不足兩期時只留一行提示，不另佔一個大區塊。
        render_rate_section(dataset, product_ids=comparison_ids, key="comparison_rate")
        return
    with section_card("宣告利率走勢與月異動", "rate_trend", "套用上方並排比較所選商品"):
        render_rate_section(dataset, product_ids=comparison_ids, key="comparison_rate")
