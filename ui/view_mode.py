"""顯示模式：一般使用者（預設）或技術細節模式；外部套件：streamlit。

技術細節模式顯示各種 ID、引用檢查流程與待補統計，供查核與除錯；一般模式只留使用者需要的資訊。
獨立成模組，避免 ui.common 與 ui.evidence 互相匯入。
"""

import os

import streamlit as st

TECH_DETAILS_KEY = "show_tech_details"
# 設為 "1" 時預設開啟（評審展示或測試用）；之後以使用者在側邊欄的切換為準。
TECH_DETAILS_ENV = "INSURRADAR_SHOW_TECH_DETAILS"


def default_view_mode():
    return os.environ.get(TECH_DETAILS_ENV) == "1"


def init_view_mode():
    st.session_state.setdefault(TECH_DETAILS_KEY, default_view_mode())


def show_tech_details():
    # 側邊欄開關尚未建立時（例如單獨渲染元件）沿用環境變數預設值。
    return bool(st.session_state.get(TECH_DETAILS_KEY, default_view_mode()))
