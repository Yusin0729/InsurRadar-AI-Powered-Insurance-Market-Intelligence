"""完整快照 Dashboard：KPI 圖卡、宣告利率比較、待追查、觀察與情報摘要；
外部套件：streamlit、altair（Streamlit 既有相依）。"""

from collections import Counter
from datetime import datetime
import json

import altair as alt
import streamlit as st

from services.data_service import get_insights, get_investigations, get_news, get_products, get_rate_trend
from services.llm_service import get_gemini_config, run_ai_analysis
from ui.cards import (
    PRIORITY_COLORS, PRIORITY_LABELS, PRIORITY_ORDER, badge_line, format_datetime, list_row,
    render_insight_row, render_investigations, render_kpi_cards, section_card,
)
from ui.common import render_page_header
from ui.view_mode import show_tech_details
from ui.evidence import evidence_button
from ui.rates import RATE_NOTE, format_rate, readable, render_rate_summary, series_names


CATEGORY_LABELS = {"regulatory": "監理", "product": "商品", "interest_rate": "利率", "market": "市場"}
# 圖表沿用 config.toml 的深綠主題色；同色系深淺區分類別，圖例另附文字。
BRAND_GREENS = ["#008A66", "#42CB83", "#063E32", "#7B9D8D", "#B8D7C9",
                "#165744", "#5FB894", "#2E6B58", "#9BC7B3", "#D7E3DC"]
REVIEWED_STATUSES = {"confirmed", "rejected"}
OPEN_STATUSES = {"open", "in_review"}


def latest_rate_rows(dataset):
    """最新月份各序列宣告利率；缺值保留為 None，不沿用前月。回傳（月份, 列）。"""
    trend = get_rate_trend(dataset)
    if not trend["months"]:
        return None, []
    month = trend["months"][-1]
    rows = []
    for item, name in zip(trend["series"], series_names(trend["series"])):
        point = next((p for p in item["points"] if p["period_month"] == month), None)
        rows.append({"商品": name, "保險公司": item["company_name"], "product_id": item["product_id"],
                     "宣告利率": point["rate_percent"] if point else None})
    return month, rows


def dashboard_data(dataset):
    """讀取完整快照；不套用競品比較頁的任何篩選條件。"""
    products = get_products(dataset)
    insights = get_insights(dataset)
    news = get_news(dataset)
    investigations = get_investigations(dataset)
    company_names = {item["company_id"]: item["company_name"] for item in products}
    company_counts = Counter(item["company_id"] for item in products)
    rate_month, rate_rows = latest_rate_rows(dataset)
    open_items = [item for item in investigations if item["status"] in OPEN_STATUSES]
    return {
        "products": products, "insights": insights, "news": news, "investigations": investigations,
        "company_rows": [{"公司 ID": company_id, "保險公司": name, "商品數": company_counts[company_id]}
                         for company_id, name in company_names.items()],
        "rate_month": rate_month, "rate_rows": rate_rows,
        "rated_product_ids": {row["product_id"] for row in rate_rows if row["宣告利率"] is not None},
        "reviewed_insights": sum(item.get("conclusion_review_status") in REVIEWED_STATUSES for item in insights),
        "open_priorities": Counter(item["priority"] for item in open_items),
        "kpis": {
            "保險公司數": len(company_names), "商品數": len(products), "觀察數": len(insights),
            "未結案待追查數": len(open_items),
        },
    }


def ordered_news(news):
    """只依真實存在的發布時間排序，未知日期另外展示。"""
    dated = sorted((item for item in news if item["published_at"] is not None),
                   key=lambda item: datetime.fromisoformat(item["published_at"].upper()), reverse=True)
    undated = [item for item in news if item["published_at"] is None]
    return dated, undated


# ---------- KPI 小圖（皆由快照計算） ----------

def mini_company_bars(company_rows):
    def draw():
        chart = alt.Chart(alt.Data(values=company_rows)).mark_bar(cornerRadius=2).encode(
            x=alt.X("保險公司:N", sort=None, axis=None),
            y=alt.Y("商品數:Q", axis=None),
            color=alt.value(BRAND_GREENS[0]),
            tooltip=["保險公司:N", "商品數:Q"],
        ).properties(height=44)
        st.altair_chart(chart, width="stretch", alt="各保險公司商品數小長條圖")
    return draw


def mini_ratio(done, total):
    def draw():
        st.progress(done / total if total else 0.0)
    return draw


def mini_priorities(priorities):
    def draw():
        badges = [(f"{PRIORITY_LABELS[key]} {priorities[key]}", PRIORITY_COLORS[key])
                  for key in sorted(priorities, key=PRIORITY_ORDER.get)]
        st.markdown(badge_line(badges) if badges else ":gray-badge[無未結案]")
    return draw


def kpi_items(data, dataset):
    kpis, products = data["kpis"], data["products"]
    rated = len(data["rated_product_ids"] & {item["product_id"] for item in products})
    reviewed_note = "結論已複核（模擬紀錄）" if dataset["data_mode"] == "mock" else "結論已複核"
    return [
        ("保險公司數", kpis["保險公司數"], "account_balance",
         "各公司商品數" if data["company_rows"] else "目前沒有商品與公司資料",
         mini_company_bars(data["company_rows"]) if data["company_rows"] else None),
        ("商品數", kpis["商品數"], "verified_user",
         f"{rated} / {kpis['商品數']} 有 {data['rate_month']} 宣告利率" if data["rate_month"] else "無宣告利率月份",
         mini_ratio(rated, kpis["商品數"])),
        ("觀察數", kpis["觀察數"], "lightbulb", f"{data['reviewed_insights']} / {kpis['觀察數']} {reviewed_note}",
         mini_ratio(data["reviewed_insights"], kpis["觀察數"])),
        ("未結案待追查數", kpis["未結案待追查數"], "flag", "含待處理與複核中",
         mini_priorities(data["open_priorities"])),
    ]


# ---------- 各區塊 ----------

def render_rate_compare(data):
    month, rows = data["rate_month"], data["rate_rows"]
    with section_card("宣告利率比較", "rate_compare",
                      f"{month} · 依商品原順序，非排名；{RATE_NOTE}" if month else None):
        if not rows:
            st.info("目前沒有宣告利率資料。")
            return
        valued = [row for row in rows if row["宣告利率"] is not None]
        if valued:
            render_rate_dots(month, valued)
        missing = [row["商品"] for row in rows if row["宣告利率"] is None]
        if missing:
            st.caption("本月資料不足（不沿用前月）：" + "、".join(missing))


def render_rate_dots(month, valued):
    """點圖：各商品一列，灰色軌道＋圓點；橫軸只涵蓋實際數值範圍，讓差距看得出來。

    圓點不像長條有「從零起算的長度」，非零起點不會誇大比例；最高值以品牌主色標示，其餘用淡色。
    """
    values = [row["宣告利率"] for row in valued]
    low, high = min(values), max(values)
    padding = max((high - low) * 0.25, 0.1)
    domain = [low - padding, high + padding * 1.6]  # 右側多留空間給數值標籤，避免被切掉
    data = [dict(row, 標示=format_rate(row["宣告利率"]), 起點=domain[0], 終點=domain[1],
                 本月最高="本月最高" if row["宣告利率"] == high else "其他")
            for row in valued]
    base = alt.Chart(alt.Data(values=data)).encode(
        y=alt.Y("商品:N", sort=None, title=None, axis=alt.Axis(labelLimit=240, domain=False, ticks=False)),
    )
    x_scale = alt.Scale(domain=domain, zero=False, nice=False)
    track = base.mark_rule(color="#E6EEE9", strokeWidth=6, strokeCap="round").encode(
        x=alt.X("起點:Q", scale=x_scale, title="宣告利率（%）｜橫軸未從 0 開始", axis=alt.Axis(format=".2f")),
        x2="終點:Q")
    color = alt.Color("本月最高:N", legend=None,
                      scale=alt.Scale(domain=["本月最高", "其他"], range=[BRAND_GREENS[0], "#9BC7B3"]))
    tooltip = ["保險公司:N", "商品:N", alt.Tooltip("標示:N", title="宣告利率")]
    dots = base.mark_circle(size=170, opacity=1).encode(
        x=alt.X("宣告利率:Q", scale=x_scale), color=color, tooltip=tooltip)
    # 數值標籤需維持文字對比：最高值用主色，其餘用次要文字色（不用淡綠）。
    label_color = alt.Color("本月最高:N", legend=None,
                            scale=alt.Scale(domain=["本月最高", "其他"], range=[BRAND_GREENS[0], "#5B7268"]))
    labels = base.mark_text(align="left", dx=12, fontWeight="bold").encode(
        x=alt.X("宣告利率:Q", scale=x_scale), text="標示:N", color=label_color)
    # 圓點與標籤的顏色比例尺須各自獨立；共用時標籤會沿用圓點的淡綠，文字對比不足。
    chart = (track + dots + labels).resolve_scale(color="independent").properties(height=max(140, 40 * len(data)))
    st.altair_chart(readable(chart), width="stretch",
                    alt=f"{month} 各商品宣告利率點圖，依商品原順序排列，非排名；深綠為本月最高值")
    leaders = "、".join(row["商品"] for row in valued if row["宣告利率"] == high)
    st.caption(f"深綠圓點為本月最高：{leaders} {format_rate(high)}；高低差請以數值為準。")


def render_insights(dataset, data):
    with section_card("AI 重點觀察", "insights"):
        mode = st.radio(
            "觀察來源模式",
            options=["mock", "gemini"],
            format_func=lambda x: ("📌 Mock 觀察" if dataset["data_mode"] == "mock" else "📌 既有觀察")
            if x == "mock" else "✨ Gemini 分析",
            horizontal=True,
            key="dashboard_insight_mode",
            label_visibility="collapsed",
        )
        tech = show_tech_details()
        if mode == "mock":
            if tech:
                st.caption("Mock／預先撰寫的模擬觀察；未呼叫 LLM。" if dataset["data_mode"] == "mock"
                           else "快照中既有的觀察；未呼叫 LLM。")
            else:
                st.caption("預先整理的模擬觀察，僅供功能展示。" if dataset["data_mode"] == "mock"
                           else "資料中既有的分析觀察。")
            if not data["insights"]:
                st.info("目前沒有觀察資料；可切換上方「Gemini 分析」產生。")
            for insight in data["insights"]:
                render_insight_row(dataset, insight)
            return
        res = st.session_state.get("gemini_dashboard_analysis")
        cfg = get_gemini_config()
        created = res.get("created_at", "")[:19].replace("T", " ") if res else ""
        if res and res.get("status") == "success":
            st.caption(f"✨ Gemini 即時分析完成（模型：`{res.get('model')}`｜生成時間：`{created} UTC`）" if tech
                       else f"AI 分析完成（{created} UTC）")
        else:
            st.caption(f"✨ 透過 Gemini 交叉分析商品規格、利率與依據原文（預設模型：`{cfg['model']}`）" if tech
                       else "以 AI 分析目前的商品與利率資料，產出附引用來源的觀察。")
        trigger_btn_label = "重新產生 AI 分析" if (res and res.get("status") == "success") else "產生 AI 分析"
        if st.button(trigger_btn_label, key="dashboard_btn_run_llm", type="primary",
                     icon=":material/psychology:", width="stretch"):
            with st.spinner("Gemini 分析進行中，正在進行多維度交叉驗證..."):
                res = run_ai_analysis(dataset)
                st.session_state["gemini_dashboard_analysis"] = {**res, "dataset_id": dataset["dataset_id"]}
                st.rerun()
        if not res:
            st.caption("產出結構化觀察後，會自動檢驗證據 ID 是否存在與數值是否一致。" if tech
                       else "產生後會自動核對每則觀察的引用來源與數值。")
            if not cfg["api_key"]:
                st.warning("⚠️ 尚未偵測到 `GEMINI_API_KEY`。請在 `.env` 或 Streamlit secrets 中設定。" if tech
                           else "目前無法使用 AI 分析，請聯絡系統管理員。")
        elif res.get("status") == "success":
            llm_insights = res.get("insights", [])
            if not llm_insights:
                st.info("AI 分析未產生有效觀察項目。")
            for insight in llm_insights:
                render_insight_row(dataset, insight, source_kind="gemini_insight", row_key="gemini_row")
        elif res.get("status") == "insufficient_data":
            st.warning(f"資料不足：{res.get('error_message')}")
        else:
            st.error(f"AI 分析失敗：{res.get('error_message')}")
            if res.get("rejected_insights"):
                with st.expander(f"被拒絕的觀察（共 {len(res['rejected_insights'])} 項）"):
                    for rej in res["rejected_insights"]:
                        st.caption(f"原因：{', '.join(rej['reasons'])}")
                        st.code(json.dumps(rej["raw_item"], ensure_ascii=False, indent=2), language="json")


def render_news_summary(item):
    if not item["summary_points"]:
        st.info("新聞摘要待補。")
    st.markdown("\n".join(f"{position}. {point['text']}"
                          for position, point in enumerate(item["summary_points"], 1)))


def render_news_links(dataset, item, companies, products):
    """市場情報頁的關聯與原文連結；技術細節模式另列逐條摘要引用與 ID。"""
    if not show_tech_details():
        related = "、".join(companies.get(cid, cid) for cid in item["company_ids"])
        if related:
            st.caption(f"相關公司：{related}")
        if item["source_url"]:
            st.link_button("開啟原文", item["source_url"], icon=":material/open_in_new:")
        return
    with st.expander("查看引用與關聯"):
        for position, point in enumerate(item["summary_points"], 1):
            st.caption(f"摘要 {position} 引用：" + ("、".join(point["evidence_ids"]) or "未提供引用"))
            evidence_button(dataset, point["evidence_ids"], source_kind="news_summary",
                            source_id=f"{item['news_id']}_{position}", label=f"摘要 {position} 證據")
        st.caption(f"情報 ID：{item['news_id']}")
        st.caption("相關公司：" + ("、".join(companies.get(cid, cid) for cid in item["company_ids"])
                                   or "未提供公司關聯"))
        st.write("相關商品：" + ("、".join(products.get(pid, pid) for pid in item["product_ids"])
                                 or "未提供商品關聯"))
        st.caption("情報引用：" + ("、".join(item["evidence_ids"]) or "未提供引用"))
    if item["source_url"]:
        st.link_button("開啟原文", item["source_url"], icon=":material/open_in_new:")
    else:
        st.caption("新聞來源網址待補；可透過證據檢視已有來源資訊。")


def render_news_row(dataset, item, *, companies=None, products=None):
    """總覽與市場情報共用的情報列：分類標籤、發布者與時間資訊列、右上「來源」按鈕。

    傳入 companies／products（市場情報頁）時摘要直接以淺底區塊展開並附關聯；
    否則（總覽）摘要收在「查看摘要」。
    """
    badges = [(CATEGORY_LABELS[item["category"]], "blue")]
    meta = [("apartment", item["publisher"] or "發布者待補"),
            ("schedule", format_datetime(item["published_at"], "發布日期待確認"))]
    with list_row(f"news_row_{item['news_id']}", item["title"], badges,
                  lambda: evidence_button(dataset, item["evidence_ids"], source_kind="news",
                                          source_id=item["news_id"], label="來源"), meta=meta):
        if companies is None:
            with st.expander("查看摘要"):
                render_news_summary(item)
            return
        with st.container(key=f"news_summary_{item['news_id']}"):
            render_news_summary(item)
        render_news_links(dataset, item, companies, products)


def render_news(dataset, data):
    if not data["news"]:
        with section_card("宣告利率異動摘要", "rate_summary"):
            st.info("目前沒有市場情報；以下依快照宣告利率列出月異動，不是新聞。")
            render_rate_summary(dataset)
        return
    dated, undated = ordered_news(data["news"])
    with section_card("最新市場情報摘要", "news", "快照既有摘要，未執行新聞分析" if show_tech_details()
                      else "資料中既有的情報摘要"):
        for item in dated[:5]:
            render_news_row(dataset, item)
        if undated:
            st.caption(f"發布日期待確認（{len(undated)} 則）")
            for item in undated:
                render_news_row(dataset, item)


def render_dashboard(dataset):
    data = dashboard_data(dataset)
    render_page_header(dataset, "總覽儀表板",
                       "保險市場競品情報總覽 · 統計範圍：完整資料快照，不受競品比較庫篩選條件影響"
                       if show_tech_details() else "保險市場競品情報總覽 · 統計全部資料，不受比較庫篩選影響")
    render_kpi_cards(kpi_items(data, dataset))
    with st.container(key="grid_dashboard_main"):
        chart_col, list_col = st.columns([2, 1], gap="medium")
    with chart_col:
        render_rate_compare(data)
    with list_col:
        open_count = data["kpis"]["未結案待追查數"]
        with section_card("待追查事項", "investigations", f"未結案 {open_count} 項"):
            render_investigations(dataset, data["investigations"])
    # 第三列兩欄（原三欄太擠）；商品分布已由第一張 KPI 卡的小長條圖呈現。
    with st.container(key="grid_dashboard_cards"):
        insight_col, news_col = st.columns(2, gap="medium")
    with insight_col:
        render_insights(dataset, data)
    with news_col:
        render_news(dataset, data)
