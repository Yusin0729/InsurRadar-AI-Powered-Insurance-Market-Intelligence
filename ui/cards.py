"""觀察與待追查事項共用卡片（總覽與助手頁）；外部套件：streamlit。"""

import streamlit as st

from ui.evidence import evidence_button, render_insight_review


PRIORITY_LABELS = {"high": "高", "medium": "中", "low": "低"}
STATUS_LABELS = {"open": "待處理", "in_review": "複核中", "resolved": "已結案"}
PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}
# 待補欄位代號沿用 B 組工作簿；csv_y*_guaranteed 的原文未標示保證，顯示時改用欄名。
MISSING_FIELD_LABELS = {
    "annual_premium": "年繳保費", "sum_assured": "基本保險金額",
    "csv_y6_guaranteed": "第 6 年末解約金（基本保險金額欄）",
    "csv_y10_guaranteed": "第 10 年末解約金（基本保險金額欄）",
    "csv_y20_guaranteed": "第 20 年末解約金（基本保險金額欄）",
    "csv_y10_projected": "第 10 年末解約金合計（非保證試算）",
    "death_benefit_y10": "第 10 年末身故保險金（非保證試算）",
}


def render_insight_card(dataset, insight, *, source_kind="insight", card_key="insight_card"):
    """source_kind=gemini_insight 時，證據視窗會到即時分析結果查找觀察。"""
    live = source_kind == "gemini_insight"
    with st.container(border=True, key=f"{card_key}_{insight['insight_id']}"):
        st.write(f"**{insight['title']}**")
        st.write(insight["statement"])
        with st.expander("觀察追溯資訊"):
            st.caption(f"觀察 ID：{insight['insight_id']}" + ("（AI 即時分析產出）" if live else ""))
            st.caption("關聯商品 ID：" + ("、".join(insight["product_ids"]) or "全域觀察"))
            st.caption("引用證據 ID：" + ("、".join(insight["evidence_ids"]) or "未提供引用"))
            if live:
                st.caption(f"生成模式：{insight['generation_mode']}｜資料性質："
                           f"{'模擬資料分析' if insight['is_mock'] else '真實資料分析'}")
        render_insight_review(insight, dataset)
        evidence_button(dataset, insight["evidence_ids"], source_kind=source_kind,
                        source_id=insight["insight_id"], label="檢視觀察證據")


def render_investigations(dataset, investigations, *, detailed=False):
    """未結案在前、優先級由高至低；detailed 另列待查 ID、商品與證據 ID。"""
    if not investigations:
        st.info("目前沒有待追查事項。")
    for item in sorted(investigations, key=lambda value: (
        value["status"] == "resolved", PRIORITY_ORDER[value["priority"]]
    )):
        with st.container(border=True, key=f"investigation_card_{item['investigation_id']}"):
            st.write(f"**{item['title']}**")
            st.caption((f"{item['investigation_id']}｜" if detailed else "")
                       + f"優先級：{PRIORITY_LABELS[item['priority']]}｜{STATUS_LABELS[item['status']]}")
            st.write(item["reason"])
            if detailed:
                st.caption("關聯商品 ID：" + ("、".join(item["product_ids"]) or "未提供商品關聯"))
            st.caption("待補欄位：" + ("、".join(MISSING_FIELD_LABELS.get(name, name) for name in item["missing_fields"]) or "未列出"))
            st.write("建議處理：" + item["suggested_action"])
            if detailed:
                st.caption("引用證據 ID：" + ("、".join(item["evidence_ids"]) or "未提供引用"))
            evidence_button(dataset, item["evidence_ids"], source_kind="investigation",
                            source_id=item["investigation_id"], label="檢視待查證據")
