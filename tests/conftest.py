"""pytest 共用設定：測試專用模擬快照與顯示模式；外部套件：pytest。

- 網站預設只載入真實快照（data/real/dataset.json，不進版本庫）；模擬快照只存放在
  tests/fixtures/mock_dataset.json。測試期間把預設路徑指向該檔，讓測試不依賴真實資料。
- 既有介面測試以「顯示技術細節」模式執行：保留各種 ID、引用檢查流程與待補統計，
  據此檢查可追溯性。一般使用者模式（預設關閉）的精簡畫面由 test_user_view.py 另外驗證。
"""

import os
from pathlib import Path

from services import data_service

MOCK_FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "mock_dataset.json"

os.environ.setdefault("INSURRADAR_SHOW_TECH_DETAILS", "1")
data_service.DEFAULT_DATASET_PATH = MOCK_FIXTURE_PATH
