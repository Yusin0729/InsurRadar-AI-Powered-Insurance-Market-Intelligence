"""觀察、待追查與情報共用的清單列、狀態標籤與日期格式（各頁共用）；外部套件：streamlit。"""

from datetime import datetime

import streamlit as st

from services.validation import validate_insight_evidence
from ui.evidence import evidence_button, render_insight_review
from ui.view_mode import show_tech_details


PRIORITY_LABELS = {"high": "高", "medium": "中", "low": "低"}
STATUS_LABELS = {"open": "待處理", "in_review": "複核中", "resolved": "已結案"}
PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}
PRIORITY_COLORS = {"high": "red", "medium": "orange", "low": "gray"}
STATUS_COLORS = {"open": "blue", "in_review": "violet", "resolved": "gray"}
# 待補欄位代號沿用 B 組工作簿；csv_y*_guaranteed 的原文未標示保證，顯示時改用欄名。
MISSING_FIELD_LABELS = {
    "annual_premium": "年繳保費", "sum_assured": "基本保險金額",
    "csv_y6_guaranteed": "第 6 年末解約金（基本保險金額欄）",
    "csv_y10_guaranteed": "第 10 年末解約金（基本保險金額欄）",
    "csv_y20_guaranteed": "第 20 年末解約金（基本保險金額欄）",
    "csv_y10_projected": "第 10 年末解約金合計（非保證試算）",
    "death_benefit_y10": "第 10 年末身故保險金（非保證試算）",
}


def render_kpi_cards(items):
    """總覽與比較頁共用 KPI 圖卡。

    items 為 (標籤, 數值, Material 圖示名, 說明[, 小圖函式]) 清單；小圖函式無參數，
    只可繪製由快照計算出的真實數值，不得放入推估或補造的趨勢。
    """
    with st.container(key="kpis"):
        for index, (column, item) in enumerate(zip(st.columns(len(items)), items)):
            label, value, icon, note = item[:4]
            draw_extra = item[4] if len(item) > 4 else None
            with column.container(border=True, key=f"kpi_card_{index}"):
                # 圖示與標籤同一行；metric 標籤收合但保留供螢幕閱讀器與測試讀取。
                st.markdown(f":material/{icon}: {label}")
                st.metric(label, value, label_visibility="collapsed")
                if draw_extra:
                    draw_extra()
                st.caption(note)


def section_card(title, key, subtitle=None):
    """各頁區塊共用的白色圖卡：標題 + 灰色副標；回傳容器供 with 使用。"""
    card = st.container(border=True, key=f"section_{key}")
    with card:
        st.subheader(title)
        if subtitle:
            st.caption(subtitle)
    return card


def format_datetime(value, missing="日期待確認"):
    """ISO 時間 → YYYY-MM-DD HH:MM（保留原時區的當地時間，不換算）；無法解析時原樣顯示。"""
    if not value:
        return missing
    try:
        return datetime.fromisoformat(value.upper()).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(value)


def badge_line(badges):
    """以 Markdown badge 指令排成一行；badges 為 (文字, 顏色) 清單。"""
    return " ".join(f":{color}-badge[{text}]" for text, color in badges)


def insight_badges(status):
    """狀態完全取自 validate_insight_evidence；缺漏與待補必須在卡片上可見。"""
    badges = []
    if status["missing_evidence_ids"] or not status["references_valid"]:
        badges.append(("引用缺漏", "red"))
    else:
        badges.append(("引用有效", "green"))
    if status["incomplete_evidence"] or not status["evidence_complete"]:
        badges.append(("證據待補", "orange"))
    if status["can_display_as_verified"] and not status["is_mock"]:
        badges.append(("已驗證", "green"))
    elif status["conclusion_review_status"] == "rejected":
        badges.append(("結論已退回", "red"))
    elif status["conclusion_review_status"] == "confirmed":
        badges.append(("結論已確認（模擬）" if status["is_mock"] else "結論已確認", "gray"))
    else:
        badges.append(("結論待複核", "orange"))
    if status["is_mock"]:
        badges.append(("模擬資料", "gray"))
    return badges


def render_share_list(rows):
    """「名稱＋數量＋占比＋進度條」清單；rows 為 (名稱, 數量)。

    條長為占全部的比例（非以最大值為滿格），數量相同時不會每條都滿格、看不出差異。
    """
    if not rows:
        st.caption("沒有可統計的資料。")
        return
    total = sum(count for _, count in rows) or 1
    for label, count in rows:
        st.markdown(f"{label}　**{count}**　:gray[{count / total:.0%}]")
        st.progress(count / total)


def meta_line(items):
    """資訊列：(Material 圖示名, 文字) 排成一行，例如發布者與時間；空值略過。"""
    return "　".join(f":material/{icon}: {text}" for icon, text in items if text)


def list_row(key, title, badges, draw_action, meta=None):
    """全站統一的清單列（觀察、待追查、情報）。

    固定閱讀路線：標題 → 狀態標籤 → 資訊列（可省略），操作按鈕固定在右上；
    呼叫端於 with 內接著放詳細內容（摘要、全文等）。
    """
    row = st.container(key=key)
    with row:
        text, action = st.columns([4, 1], vertical_alignment="top")
        # 標題與標籤分成兩個元素，避免放大字級後標籤底色壓到上下行。
        text.markdown(f"**{title}**")
        text.markdown(badge_line(badges))
        if meta:
            text.caption(meta_line(meta))
        with action:
            draw_action()
    return row


def primary_insight_badge(status):
    """一般模式只顯示一個最重要的狀態；判斷完全取自 validate_insight_evidence，不自行推論。"""
    if status["missing_evidence_ids"] or not status["references_valid"]:
        return "引用缺漏", "red"
    if status["incomplete_evidence"] or not status["evidence_complete"]:
        return "證據不完整", "orange"
    if status["can_display_as_verified"] and not status["is_mock"]:
        return "已驗證", "green"
    if status["conclusion_review_status"] == "rejected":
        return "結論已退回", "red"
    if status["conclusion_review_status"] == "confirmed":
        return ("已確認（模擬）", "gray") if status["is_mock"] else ("已確認", "green")
    return "待複核", "orange"


def render_insight_row(dataset, insight, *, source_kind="insight", row_key="insight_row"):
    """觀察以一列呈現；全文收在展開欄。技術細節模式另列 ID 與完整檢查結果。"""
    live = source_kind == "gemini_insight"
    status = validate_insight_evidence(insight, dataset)
    tech = show_tech_details()
    badges = insight_badges(status) if tech else [primary_insight_badge(status)]
    product_count = len(insight["product_ids"])
    meta = [("inventory_2", f"關聯 {product_count} 項商品" if product_count else "全市場觀察"),
            ("description", f"引用 {len(insight['evidence_ids'])} 筆來源")]
    with list_row(f"{row_key}_{insight['insight_id']}", insight["title"], badges,
                  lambda: evidence_button(dataset, insight["evidence_ids"], source_kind=source_kind,
                                          source_id=insight["insight_id"], label="證據"), meta=meta):
        with st.expander("查看全文與追溯" if tech else "查看全文"):
            st.write(insight["statement"])
            if not tech:
                if status["is_mock"]:
                    st.caption("模擬觀察，不代表真實市場結論。")
                elif not status["can_display_as_verified"]:
                    st.caption("尚未完成人工複核，僅供參考。")
                return
            st.caption(f"觀察 ID：{insight['insight_id']}" + ("（AI 即時分析產出）" if live else ""))
            st.caption("關聯商品 ID：" + ("、".join(insight["product_ids"]) or "全域觀察"))
            st.caption("引用證據 ID：" + ("、".join(insight["evidence_ids"]) or "未提供引用"))
            if live:
                st.caption(f"生成模式：{insight['generation_mode']}｜資料性質："
                           f"{'模擬資料分析' if insight['is_mock'] else '真實資料分析'}")
            render_insight_review(insight, dataset)


def render_investigations(dataset, investigations):
    """未結案在前、優先級由高至低；每項一列，原因與建議處理收在展開欄。"""
    if not investigations:
        st.info("目前沒有待追查事項。")
    for item in sorted(investigations, key=lambda value: (
        value["status"] == "resolved", PRIORITY_ORDER[value["priority"]]
    )):
        if show_tech_details():
            badges = [(f"{PRIORITY_LABELS[item['priority']]}優先", PRIORITY_COLORS[item["priority"]]),
                      (STATUS_LABELS[item["status"]], STATUS_COLORS[item["status"]])]
        else:
            # 一般模式合併為一個標籤，以優先級配色。
            badges = [(f"{PRIORITY_LABELS[item['priority']]}優先・{STATUS_LABELS[item['status']]}",
                       PRIORITY_COLORS[item["priority"]])]
        with list_row(f"investigation_row_{item['investigation_id']}", item["title"], badges,
                      lambda item=item: evidence_button(
                          dataset, item["evidence_ids"], source_kind="investigation",
                          source_id=item["investigation_id"], label="證據")):
            with st.expander("查看原因與建議"):
                st.write(item["reason"])
                st.write("建議處理：" + item["suggested_action"])
                if show_tech_details():
                    st.caption("待補欄位：" + ("、".join(MISSING_FIELD_LABELS.get(name, name)
                                                      for name in item["missing_fields"]) or "未列出"))
