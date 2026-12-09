"""宣告利率走勢圖、月異動表與摘要；外部套件：streamlit、altair（Streamlit 既有相依）。"""

from collections import Counter
from decimal import Decimal

import altair as alt
import streamlit as st

from services.data_service import get_rate_changes, get_rate_trend
from ui.evidence import evidence_button
from ui.view_mode import show_tech_details


RATE_NOTE = "宣告利率非保證，可能調整"
# 固定順序的類別色、標記與線型（三者並用，不單靠顏色辨識）。
SERIES_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
SERIES_SHAPES = ["circle", "square", "triangle-up", "diamond", "cross", "triangle-down",
                 "triangle-right", "triangle-left"]
SERIES_DASHES = [[1, 0], [6, 3], [2, 2], [8, 3, 2, 3], [10, 4], [4, 2], [1, 3], [12, 3, 3, 3]]


def readable(chart):
    """圖表文字（座標軸、圖例、標示、提示框）統一 14px，與全站最小字級一致。"""
    return (chart.configure_axis(labelFontSize=14, titleFontSize=14)
            .configure_legend(labelFontSize=14, titleFontSize=14)
            .configure_text(fontSize=14))


def format_decimal(value, sign=""):
    """至少兩位小數；原始資料位數較多時完整保留，不四捨五入。"""
    number = Decimal(str(value))
    return f"{number:{sign}.{max(2, -number.as_tuple().exponent)}f}"


def format_rate(value):
    return "資料不足" if value is None else f"{format_decimal(value)}%"


def format_points(points):
    return "持平（0.00 個百分點）" if points == 0 else f"{format_decimal(points, '+')} 個百分點"


def product_labels(products):
    """商品顯示名稱；同名時才補公司，仍重複才補 ID，確保欄名與選項唯一。"""
    names = {item["product_id"]: item["product_name"] for item in products}
    for field in ("company_name", "product_id"):
        repeated = Counter(names.values())
        names = {item["product_id"]: names[item["product_id"]]
                 + (f"（{item[field]}）" if repeated[names[item["product_id"]]] > 1 else "") for item in products}
    return names


def series_names(series):
    """走勢序列名稱；同商品有多種適用條件時附上條件。"""
    labels = product_labels(list({item["product_id"]: item for item in series}.values()))
    repeated = Counter(item["product_id"] for item in series)
    return [labels[item["product_id"]] + (
        f"｜{item['applicable_conditions'] or '適用條件待補'}" if repeated[item["product_id"]] > 1 else ""
    ) for item in series]


def chart_rows(trend):
    """只輸出有數值的點；區段於缺值處換號，折線不會跨越缺月。"""
    rows = []
    for item, name in zip(trend["series"], series_names(trend["series"])):
        segment = 0
        for point in item["points"]:
            if point["rate_percent"] is None:
                segment += 1
            else:
                rows.append({"月份": point["period_month"], "商品": name, "宣告利率": point["rate_percent"],
                             "標示": format_rate(point["rate_percent"]), "區段": f"{name}#{segment}",
                             "適用條件": item["applicable_conditions"] or "資料待補"})
    return rows


def series_identity(item):
    return item["product_id"], item["applicable_conditions"]


def series_slots(series, all_series):
    """視覺樣式跟著商品走：依完整快照順序配置，篩選後不重新上色。"""
    order = [series_identity(item) for item in all_series]
    if len(order) > len(SERIES_COLORS):
        order = [series_identity(item) for item in series]
    return [order.index(series_identity(item)) for item in series]


def trend_chart(trend, all_series):
    rows, names = chart_rows(trend), series_names(trend["series"])
    slots = series_slots(trend["series"], all_series)
    values = [row["宣告利率"] for row in rows]
    padding = max((max(values) - min(values)) * 0.2, 0.05)

    def style(options):
        return alt.Scale(domain=names, range=[options[slot] for slot in slots])

    legend = alt.Legend(title=None, orient="bottom", columns=1, labelLimit=0, symbolSize=100,
                        symbolStrokeWidth=0)
    base = alt.Chart(alt.Data(values=rows)).encode(
        x=alt.X("月份:O", title="宣告利率月份", axis=alt.Axis(labelAngle=-45),
                scale=alt.Scale(domain=trend["months"])),
        y=alt.Y("宣告利率:Q", title="宣告利率（%）｜縱軸非從零起", axis=alt.Axis(format=".2f", titleAngle=0, titleAlign="left", titleAnchor="end",
                              titleX=-40, titleY=-16),
                scale=alt.Scale(domain=[min(values) - padding, max(values) + padding], zero=False, nice=True)),
        color=alt.Color("商品:N", scale=style(SERIES_COLORS), legend=legend),
        tooltip=[alt.Tooltip("商品:N"), alt.Tooltip("月份:O"), alt.Tooltip("標示:N", title="宣告利率"),
                 alt.Tooltip("適用條件:N")],
    )
    line = base.mark_line(strokeWidth=2, strokeJoin="round").encode(
        detail="區段:N", strokeDash=alt.StrokeDash("商品:N", scale=style(SERIES_DASHES), legend=legend))
    points = base.mark_point(filled=True, size=90, opacity=1).encode(
        shape=alt.Shape("商品:N", scale=style(SERIES_SHAPES), legend=legend))
    return (line + points).properties(height=420, padding={"top": 28, "left": 5, "right": 5, "bottom": 5})


def valued_periods(trend):
    """有實際數值的月份集合；缺值月份不計入。"""
    return {point["period_month"] for item in trend["series"] for point in item["points"]
            if point["rate_percent"] is not None}


def rate_period_count(dataset, product_ids=None):
    """指定範圍內有宣告利率數值的月份數；少於兩期時無法畫走勢。"""
    return len(valued_periods(get_rate_trend(dataset, product_ids=product_ids)))


def render_rate_trend(dataset, product_ids=None):
    """資料少於兩期時只顯示提示並回傳 False。"""
    trend = get_rate_trend(dataset, product_ids=product_ids)
    trend["series"] = [item for item in trend["series"]
                       if any(point["rate_percent"] is not None for point in item["points"])]
    periods = valued_periods(trend)
    if len(periods) < 2:
        st.info(f"目前範圍只有 {len(periods)} 期宣告利率數值" + (f"（{next(iter(periods))}）" if periods else "")
                + "，至少需要兩期才能顯示走勢與月增減。")
        return False
    if len(trend["series"]) > len(SERIES_COLORS):
        st.info(f"目前範圍有 {len(trend['series'])} 條走勢，圖上難以辨識；請縮小範圍至 {len(SERIES_COLORS)} 條以內。"
                "月異動表仍完整列出。")
    else:
        st.altair_chart(readable(trend_chart(trend, get_rate_trend(dataset)["series"])), width="stretch",
                        alt="各商品宣告利率逐月走勢折線圖；異動數值可於月異動表查閱。")
    if show_tech_details():
        st.caption(f"{RATE_NOTE}，也不是保證報酬或 IRR。縱軸非從零起，高低差請以數值為準；"
                   "缺值月份斷線，不沿用、不補值；顏色與圖例順序不代表排名。")
    else:
        st.caption(f"{RATE_NOTE}。縱軸未從 0 開始，高低差請以數值為準；缺資料的月份不補值。")
    return True


def change_rows(changes):
    return [{
        "異動月份": f"{item['from_month']} → {item['to_month']}", "保險公司": item["company_name"],
        "商品名稱": item["product_name"], "前期": format_rate(item["from_rate"]),
        "本期": format_rate(item["to_rate"]), "月增減": format_points(item["change_points"]),
        "適用條件": item["applicable_conditions"] or "資料待補",
        "證據 ID": "、".join(item["evidence_ids"]) or "資料待補",
    } for item in changes]


def render_change_table(dataset, changes, *, key):
    """異動表與單筆證據；預設只列有增減的月份，可切換顯示持平。"""
    moved = [item for item in changes if item["change_points"] != 0]
    st.write("**月異動表**")
    if not changes:
        st.info("沒有相鄰兩個月都有數值且適用條件相同的資料，無法計算月增減。")
        return
    st.caption(f"可比較 {len(changes)} 組相鄰月份，其中 {len(moved)} 組有增減。"
               + ("只比較同商品且適用條件相同者；條件待補時僅代表兩期紀錄都未載明條件，仍須核對來源。"
                  if show_tech_details() else "只比較同商品、同條件的數值。"))
    shown = changes if st.checkbox("顯示持平月份", key=f"{key}_show_flat") else moved
    if not shown:
        st.info("可比較的月份均持平，沒有增減。")
        return
    st.dataframe(change_rows(shown), hide_index=True, width="stretch",
                 column_order=["異動月份", "保險公司", "商品名稱", "前期", "本期", "月增減", "適用條件"])
    labels = {item["to_rate_id"]: f"{item['to_month']}｜{item['product_name']}｜{format_points(item['change_points'])}"
              for item in shown}
    choice_key = f"{key}_choice"
    if st.session_state.get(choice_key) not in labels:
        st.session_state.pop(choice_key, None)
    choice = st.selectbox("選擇異動紀錄以檢視證據", list(labels), format_func=labels.get, key=choice_key)
    selected = next(item for item in shown if item["to_rate_id"] == choice)
    if show_tech_details():
        st.caption("前後兩期證據 ID：" + ("、".join(selected["evidence_ids"]) or "資料待補"))
    evidence_button(dataset, selected["evidence_ids"], source_kind="rate_change", source_id=choice,
                    label="檢視前後兩期證據")


def render_rate_section(dataset, *, product_ids=None, key):
    if render_rate_trend(dataset, product_ids):
        render_change_table(dataset, get_rate_changes(dataset, product_ids=product_ids), key=key)


def render_rate_summary(dataset, *, limit=3):
    """總覽用：快照最新月份的利率與上月差，另列最近的增減紀錄；最新月份無值不沿用前月。"""
    trend = get_rate_trend(dataset)
    if not trend["series"]:
        st.caption("目前沒有宣告利率資料。")
        return
    changes = get_rate_changes(dataset)
    by_rate = {item["to_rate_id"]: item for item in changes}
    rows = []
    for item, name in zip(trend["series"], series_names(trend["series"])):
        latest = item["points"][-1]
        change = by_rate.get(latest["rate_id"])
        rows.append({"保險公司": item["company_name"], "商品名稱": name,
                     "宣告利率": format_rate(latest["rate_percent"]),
                     "與上月差": format_points(change["change_points"]) if change else "無法比較"})
    st.write(f"**最新月份：{trend['months'][-1]}**")
    st.dataframe(rows, hide_index=True, width="stretch")
    moved = [item for item in changes if item["change_points"] != 0]
    if moved:
        st.write("**近期增減紀錄**")
    else:
        st.caption("快照內可比較的相鄰月份沒有增減紀錄。")
    for item in moved[:limit]:
        with st.container(border=True, key=f"rate_change_card_{item['to_rate_id']}"):
            st.write(f"**{item['product_name']}**：{format_points(item['change_points'])}")
            st.caption(f"{item['company_name']}｜{item['from_month']} {format_rate(item['from_rate'])} → "
                       f"{item['to_month']} {format_rate(item['to_rate'])}")
            evidence_button(dataset, item["evidence_ids"], source_kind="rate_change",
                            source_id=item["to_rate_id"], label="檢視前後兩期證據")
    st.caption(f"{RATE_NOTE}；只比較相鄰月份且適用條件相同者，不排名。")
