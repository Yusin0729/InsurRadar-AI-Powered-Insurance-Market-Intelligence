"""一般使用者模式（技術細節關閉）的精簡畫面；外部套件：streamlit（AppTest）。

確認：預設不顯示各種 ID 與技術用語，但證據按鈕與 Mock 標示仍在；開啟開關後技術細節恢復。
"""

import os
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from services.data_service import get_insights, get_investigations, load_dataset

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


class UserViewTests(unittest.TestCase):
    def setUp(self):
        # conftest 預設開啟技術細節；本檔改回一般使用者預設值。
        env = patch.dict(os.environ, {"INSURRADAR_SHOW_TECH_DETAILS": "0"})
        env.start()
        self.addCleanup(env.stop)
        self.app = AppTest.from_file(str(APP_PATH), default_timeout=20).run()
        self.dataset = load_dataset()

    def texts(self):
        return "\n".join(item.value for kind in ("markdown", "caption", "info", "text")
                         for item in getattr(self.app, kind))

    def button_keys(self):
        return [item.key for item in self.app.button]

    def test_dashboard_hides_ids_but_keeps_evidence_and_mock_label(self):
        self.assertEqual([item.message for item in self.app.exception], [])
        self.assertFalse(self.app.session_state["show_tech_details"])
        texts = self.texts()
        for insight in get_insights(self.dataset):
            self.assertNotIn(insight["insight_id"], texts)
            self.assertIn(f"evidence_open_insight_{insight['insight_id']}", self.button_keys())
        for item in get_investigations(self.dataset):
            self.assertIn(f"evidence_open_investigation_{item['investigation_id']}", self.button_keys())
        self.assertNotIn("未呼叫 LLM", texts)
        self.assertNotIn(self.dataset["dataset_id"], texts)
        self.assertIn("Mock Data／模擬資料", texts)

    def test_toggle_restores_technical_details(self):
        self.app.toggle(key="show_tech_details").set_value(True).run()
        self.assertEqual([item.message for item in self.app.exception], [])
        texts = self.texts()
        self.assertIn(get_insights(self.dataset)[0]["insight_id"], texts)
        self.assertIn("未呼叫 LLM", texts)


if __name__ == "__main__":
    unittest.main()
