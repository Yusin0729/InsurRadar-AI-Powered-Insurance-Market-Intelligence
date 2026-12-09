"""pytest 共用設定：既有介面測試以「顯示技術細節」模式執行；外部套件：pytest。

技術細節模式保留各種 ID、引用檢查流程與待補統計，既有測試據此檢查可追溯性。
一般使用者模式（預設關閉）的精簡畫面由 test_user_view.py 另外驗證。
"""

import os

os.environ.setdefault("INSURRADAR_SHOW_TECH_DETAILS", "1")
