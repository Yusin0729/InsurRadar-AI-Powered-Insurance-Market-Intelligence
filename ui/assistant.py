"""RAG 智慧問答頁（左欄對話、右欄範例問題與說明）；外部套件：streamlit、google-genai、numpy（C 組檢索器）。

AI 重點觀察與待追查事項集中於總覽儀表板，本頁不重複顯示。
"""

from datetime import datetime, timedelta, timezone

import streamlit as st

from services.c_integration import describe_mode, get_retriever
from services.demo_cache import answer_with_demo_cache
from services.rag_service import answer_rag_query
from ui.cards import badge_line, section_card
from ui.common import render_page_header
from ui.evidence import evidence_button
from ui.view_mode import show_tech_details

TAIPEI = timezone(timedelta(hours=8))  # 台灣無日光節約，固定 UTC+8


def cache_label(msg):
    """快取回答必須明確標示；時間轉台北時間顯示。"""
    created = msg.get("cache_created_at") or ""
    try:
        created = datetime.fromisoformat(created).astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        created = created or "時間未知"
    model = f"，模型 {msg['cache_model']}" if msg.get("cache_model") else ""
    reason = ("即時 Gemini 服務忙碌或無法連線，改顯示同一快照、同一題目的" if msg.get("cache_reason") == "fallback"
              else "Demo 快取模式：顯示同一快照、同一題目的")
    return f"快取回答（預先產生於 {created}（台北時間）{model}）｜{reason}預存回答，非本次即時生成。"


def render_answer(dataset, idx, msg):
    """回答內容＋狀態標籤；快取標示保持可見，其餘檢查說明與檢索片段收進 expander。"""
    status = msg.get("status", "success")
    if status == "validation_failed":
        st.error(f"回答未通過引用或內容檢查：{msg.get('error_message')}")
        return
    if status == "error":
        st.error(msg["content"])
        return
    st.write(msg["content"])
    tech = show_tech_details()
    badges = []
    if msg.get("from_cache"):
        badges.append(("快取回答" if tech else "預存回答", "violet"))
    if status == "success":
        badges += ([("引用與內容檢查通過", "green"), ("語意支持性未驗證", "orange")] if tech
                   else [("引用已核對", "green"), ("內容待人工確認", "orange")])
    if msg.get("is_mock"):
        badges.append(("模擬資料", "gray"))
    if badges:
        st.markdown(badge_line(badges))
    if msg.get("from_cache"):
        st.caption(cache_label(msg) if tech else "這是預先產生的回答，不是本次即時生成。")
    citations = msg.get("citations", [])
    if citations:
        evidence_button(dataset, citations, source_kind="rag_answer", source_id=f"msg_{idx}",
                        label="檢視回答依據")
    retrieved = msg.get("retrieved_evidence", [])
    if not tech:
        # 一般模式只列參考來源的標題與摘錄，不顯示 ID、相關度與檢查流程。
        if retrieved:
            with st.expander(f"參考資料（{len(retrieved)} 筆）"):
                for item in retrieved:
                    st.markdown(f"**《{item['source_title']}》**")
                    st.write(item["excerpt"])
        return
    if status == "success" or msg.get("is_mock") or citations or retrieved:
        with st.expander("回答依據與檢查說明" + (f"（檢索片段 {len(retrieved)} 筆）" if retrieved else "")):
            if status == "success":
                st.caption("Gemini 生成回答｜引用存在、檢索範圍、數值出處與用語檢查通過；語意支持性未驗證，AI 結論待人工複核。")
            if msg.get("is_mock"):
                st.caption("模擬資料回答：依據 Mock 快照檢索結果生成，未經真實市場投保驗證。")
            if citations:
                st.caption("依據引用：" + "、".join(citations))
            if retrieved and msg.get("retrieval_mode"):
                st.caption(msg["retrieval_mode"])
            for item in retrieved:
                st.caption(f"[{item['evidence_id']}] 《{item['source_title']}》（相關度: {item['score']}）")
                st.write(item["excerpt"])


def sample_buttons(dataset):
    """範例問題按鈕（直排、完整文字、靠左對齊）；回傳被點選的問題。"""
    sample_questions = [
        "模擬甲人壽一號商品宣告利率為何？" if dataset["data_mode"] == "mock" else "美利大運的宣告利率是多少？",
        "哪些保險商品提供 6 年期繳費方案？",
        "各家美元保單投保年齡限制為何？",
    ]
    selected = None
    for idx, text in enumerate(sample_questions):
        if st.button(text, key=f"btn_sample_q_{idx}", icon=":material/chat:", width="stretch"):
            selected = text
    return selected


def render_samples(dataset):
    """已有對話時，範例問題移到右欄的獨立卡片。"""
    with section_card("可以這樣問", "samples", "點選直接提問；資料不足時會明確回覆"):
        return sample_buttons(dataset)


def render_scope(dataset):
    """問答檢索的資料範圍；數字直接取自目前快照。"""
    tech = show_tech_details()
    with section_card("資料範圍", "scope", "問答只檢索目前載入的快照" if tech else "問答只使用目前載入的資料"):
        mode = (":gray-badge[Mock Data／模擬資料]" if dataset["data_mode"] == "mock"
                else ":green-badge[真實資料]")
        st.markdown(mode)
        as_of = dataset["as_of"][:16].replace("T", " ")
        st.caption(f"資料基準：{as_of}｜資料集：{dataset['dataset_id']}" if tech else f"資料基準：{as_of}")
        st.markdown(badge_line([(f"商品 {len(dataset['products'])}", "gray"),
                                (f"來源文件 {len(dataset['evidence'])}" if not tech
                                 else f"證據 {len(dataset['evidence'])}", "gray"),
                                (f"情報 {len(dataset['news'])}", "gray")]))


def ask(dataset, query):
    st.session_state["rag_chat_messages"].append({
        "role": "user",
        "dataset_id": dataset["dataset_id"],
        "content": query,
    })
    with st.spinner("正在檢索相關保單與證據，並由 Gemini 生成解答..." if show_tech_details()
                    else "正在查找相關資料並產生回答…"):
        retriever = get_retriever(dataset)
        result = answer_with_demo_cache(query, dataset, retriever=retriever, answer_fn=answer_rag_query)
        st.session_state["rag_chat_messages"].append({
            "role": "assistant",
            "dataset_id": dataset["dataset_id"],
            "created_at": result.get("created_at"),
            "product_ids": sorted({pid for item in result.get("retrieved_evidence", [])
                                   for pid in item.get("product_ids", [])}),
            "content": result["answer"],
            "citations": result.get("citations", []),
            "retrieved_evidence": result.get("retrieved_evidence", []),
            "status": result.get("status", "success"),
            "verification_passed": result.get("verification_passed", False),
            "error_message": result.get("error_message"),
            "is_mock": result.get("is_mock", True),
            "retrieval_mode": ("快取回答：本次未重新檢索，以下為預先產生時的檢索片段"
                               if result.get("from_cache") else describe_mode(retriever)),
            "from_cache": bool(result.get("from_cache")),
            "cache_created_at": result.get("cache_created_at"),
            "cache_model": result.get("cache_model"),
            "cache_reason": result.get("cache_reason"),
        })
    st.rerun()


def render_assistant(dataset):
    tech = show_tech_details()
    render_page_header(dataset, "AI 分析與 RAG 助手",
                       "以自然語言詢問目前快照，回答附可追溯引用 · AI 重點觀察與待追查事項請見總覽儀表板" if tech
                       else "用一般問句詢問商品、利率與市場情報，回答會附上參考來源")
    source_note = "Mock 表示來源為模擬資料。" if dataset["data_mode"] == "mock" else "來源為目前真實資料快照，數值須以原始文件為準。"
    st.session_state.setdefault("rag_chat_messages", [])
    messages = st.session_state["rag_chat_messages"]
    with st.container(key="grid_assistant"):
        chat_col, side_col = st.columns([2, 1])
    with chat_col:
        with section_card("對話", "chat", f"共 {len(messages)} 則訊息" if messages else "尚未提問"):
            selected_sample = None
            if st.button("清空對話", key="btn_clear_rag_chat", icon=":material/delete:"):
                st.session_state["rag_chat_messages"] = []
                st.rerun()
            if not messages:
                # 空狀態直接放範例問題當引導，不留一大片空白。
                st.caption("在下方輸入問題，或從以下範例開始；資料不足時會明確回覆。")
                selected_sample = sample_buttons(dataset)
            for idx, msg in enumerate(messages):
                with st.chat_message(msg["role"]):
                    if msg["role"] == "user":
                        st.write(msg["content"])
                    else:
                        render_answer(dataset, idx, msg)
    with side_col:
        if messages:
            selected_sample = render_samples(dataset)
        render_scope(dataset)
        with section_card("使用說明", "help"):
            if tech:
                st.info(f"問答會檢索目前快照並呼叫 Gemini；{source_note}引用與內容檢查只確認來源可追溯，不代表語意支持性或人工複核已通過。每次問題獨立檢索，不解析前文指代。")
                if dataset["data_mode"] == "mock":
                    st.caption("Mock Data／模擬觀察、來源與複核紀錄，不代表真實市場結論。")
                st.caption("展示完整快照，不套用競品比較或市場情報篩選。")
            else:
                st.info("回答會附上參考來源，但內容仍需人工確認。每個問題都獨立回答，請把條件寫完整。")
                if dataset["data_mode"] == "mock":
                    st.caption("目前使用模擬資料，不代表真實市場結論。")
    # chat_input 位於頁面主體（不在欄或容器內），會固定在畫面底部。
    chat_query = st.chat_input("請輸入關於商品、宣告利率或市場情報之問題...", key="assistant_rag_chat_input")
    active_query = selected_sample or chat_query
    if active_query:
        ask(dataset, active_query)
