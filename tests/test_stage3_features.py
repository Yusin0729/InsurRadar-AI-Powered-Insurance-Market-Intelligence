"""階段 3：利率走勢與月增減、並排比較、空白頁、篩選切頁保留與待補統計；不呼叫 Gemini。

執行：python -B -m unittest discover -s tests -p test_stage3_features.py -v
外部套件：streamlit AppTest、altair（Streamlit 既有相依）。
"""

from copy import deepcopy
from decimal import Decimal
import unittest
from unittest.mock import patch
import warnings

from services.data_service import DatasetWarning, get_rate_changes, get_rate_trend, load_dataset, load_schema
from services.validation import validate_dataset
from test_app import AppTestCase, mock_dataset
from ui.common import FILTER_DEFAULTS, NOTICE_LABELS, summarize_notices
from ui.comparison import side_by_side
from ui.rates import (
    chart_rows, format_points, format_rate, product_labels, series_names, series_slots, trend_chart,
)


def add_rate(dataset, month, value, *, product=0, conditions=..., evidence_ids=None):
    """以既有紀錄複製一筆指定月份的測試利率。"""
    rate = deepcopy(dataset["rates"][product])
    rate.update(rate_id=f"mock_rate_{product}_{month}_{len(dataset['rates'])}", period_month=month,
                rate_percent=value, effective_from=None, effective_to=None)
    if conditions is not ...:
        rate["applicable_conditions"] = conditions
    if evidence_ids is not None:
        rate["evidence_ids"] = evidence_ids
    dataset["rates"].append(rate)
    return rate


class RateFunctionTests(unittest.TestCase):
    def setUp(self):
        self.dataset = mock_dataset()
        self.dataset["rates"] = self.dataset["rates"][:2]

    def test_change_uses_decimal_points_and_both_evidence(self):
        self.dataset["rates"][0]["rate_percent"] = 4.35
        previous = add_rate(self.dataset, "2026-09", 4.25, evidence_ids=["mock_evidence_001"])
        before = deepcopy(self.dataset)
        change, = get_rate_changes(self.dataset)
        self.assertEqual(change["change_points"], Decimal("0.10"))
        self.assertEqual((change["from_month"], change["to_month"]), ("2026-09", "2026-10"))
        self.assertEqual(change["from_rate_id"], previous["rate_id"])
        self.assertEqual(change["evidence_ids"], ["mock_evidence_001", "mock_evidence_007"])
        self.assertEqual(format_points(change["change_points"]), "+0.10 個百分點")
        self.assertEqual(self.dataset, before)

    def test_missing_month_null_and_other_conditions_are_not_compared(self):
        add_rate(self.dataset, "2026-08", 3.0)                      # 缺 2026-09
        add_rate(self.dataset, "2026-09", None, product=1)          # 有紀錄但缺值
        add_rate(self.dataset, "2026-09", 3.0, conditions="其他條件")
        add_rate(self.dataset, "2026-09", 3.0, conditions=None)
        self.assertEqual(get_rate_changes(self.dataset), [])

    def test_year_boundary_flat_and_unscoped_order(self):
        for month in ("2025-12", "2026-01"):
            add_rate(self.dataset, month, 3)
            add_rate(self.dataset, month, 3.0, product=1)
        changes = get_rate_changes(self.dataset)
        self.assertEqual([item["product_id"] for item in changes], ["mock_product_001", "mock_product_002"])
        self.assertTrue(all(item["to_month"] == "2026-01" and item["change_points"] == 0 for item in changes))
        self.assertEqual(format_points(changes[0]["change_points"]), "持平（0.00 個百分點）")
        self.assertEqual(get_rate_changes(self.dataset, product_ids=[]), [])
        self.assertEqual(len(get_rate_changes(self.dataset, product_ids=["mock_product_002"])), 1)

    def test_trend_keeps_gaps_and_chart_breaks_line(self):
        add_rate(self.dataset, "2026-07", 3.0)
        add_rate(self.dataset, "2026-08", 3.0)
        trend = get_rate_trend(self.dataset)
        self.assertEqual(trend["months"], ["2026-07", "2026-08", "2026-09", "2026-10"])
        points = trend["series"][0]["points"]
        self.assertEqual([item["rate_percent"] for item in points], [3.0, 3.0, None, 3.1])
        self.assertEqual((points[2]["rate_id"], points[2]["evidence_ids"]), (None, []))
        rows = [row for row in chart_rows(trend) if row["商品"] == trend["series"][0]["product_name"]]
        self.assertEqual([row["月份"] for row in rows], ["2026-07", "2026-08", "2026-10"])
        self.assertEqual(len({row["區段"] for row in rows[:2]}), 1)
        self.assertNotEqual(rows[1]["區段"], rows[2]["區段"])
        self.assertEqual(get_rate_trend({**self.dataset, "rates": []}), {"months": [], "series": []})

    def test_chart_has_discrete_months_nonzero_axis_and_redundant_encodings(self):
        add_rate(self.dataset, "2026-08", 3.0)
        trend = get_rate_trend(self.dataset)
        line, points = trend_chart(trend, trend["series"]).to_dict()["layer"]
        self.assertEqual(line["encoding"]["x"]["type"], "ordinal")
        self.assertEqual(line["encoding"]["x"]["scale"]["domain"], trend["months"])
        self.assertIs(line["encoding"]["y"]["scale"]["zero"], False)
        self.assertIn("非從零起", line["encoding"]["y"]["title"])
        self.assertIn("strokeDash", line["encoding"])
        self.assertIn("shape", points["encoding"])

    def test_series_style_follows_product_after_filtering(self):
        full = get_rate_trend(self.dataset)["series"]
        second = get_rate_trend(self.dataset, product_ids=["mock_product_002"])["series"]
        self.assertEqual(series_slots(second, full), [1])

    def test_precision_is_not_rounded_away(self):
        self.assertEqual([format_rate(value) for value in (4, 4.2, 4.255, None)],
                         ["4.00%", "4.20%", "4.255%", "資料不足"])
        self.assertEqual(format_points(Decimal("-0.005")), "-0.005 個百分點")


class SideBySideTests(unittest.TestCase):
    def setUp(self):
        self.dataset = mock_dataset()

    def columns(self, products):
        return side_by_side(products, self.dataset["rates"], get_rate_changes(self.dataset), "2026-10")

    def test_same_names_become_unique_columns_without_losing_products(self):
        products = self.dataset["products"][:3]
        for item in products:
            item["product_name"] = "模擬同名商品"
        self.assertEqual(list(product_labels(products).values()),
                         ["模擬同名商品（模擬甲人壽）（mock_product_001）",
                          "模擬同名商品（模擬甲人壽）（mock_product_002）", "模擬同名商品（模擬乙人壽）"])
        self.assertEqual(len(self.columns(products)), 3)

    def test_multiple_conditions_are_listed_one_by_one(self):
        add_rate(self.dataset, "2026-09", 3.0)
        add_rate(self.dataset, "2026-10", 0, conditions="另一條件")
        column = self.columns(self.dataset["products"][:1])["模擬甲美元傳承終身壽險（Mock）"]
        self.assertEqual(column["宣告利率（2026-10）"], "（1）3.10%  \n（2）0.00%")
        self.assertEqual(column["與上月差"], "（1）+0.10 個百分點  \n（2）無法比較（上月無相同條件的數值）")
        self.assertIn("（2）另一條件", column["利率適用條件"])
        self.assertEqual(column["繳費年期與投保年齡"].count("（"), 2)

    def test_missing_rate_and_markdown_characters_are_shown_as_text(self):
        product = self.dataset["products"][5]
        product.update(product_name="模擬_A*B $1", channels=[], benefits=[])
        (name, column), = self.columns([product]).items()
        self.assertEqual(name, r"模擬\_A\*B \$1")
        self.assertEqual(column["宣告利率（2026-10）"], "資料不足")
        self.assertEqual((column["保障特色"], column["銷售通路"]), ("資料待補", "資料待補"))
        self.dataset["rates"] = []
        self.assertEqual(self.columns([product]).popitem()[1]["宣告利率（2026-10）"], "該月份無利率紀錄")

    def test_series_names_are_unique_per_condition(self):
        add_rate(self.dataset, "2026-10", 3.0, conditions=None)
        names = series_names(get_rate_trend(self.dataset)["series"])
        self.assertEqual(len(set(names)), len(names))
        self.assertTrue(any(name.endswith("｜適用條件待補") for name in names))


class NoticeTests(unittest.TestCase):
    def test_warning_counts_match_validation_and_text_is_parseable(self):
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            dataset = load_dataset()
        warning = next(item.message for item in captured if issubclass(item.category, DatasetWarning))
        expected = validate_dataset(dataset, load_schema())["warnings"]
        counts, others = summarize_notices([str(warning)])
        self.assertEqual(dict(counts), warning.counts)
        self.assertEqual((sum(counts.values()), others), (len(expected), []))
        self.assertTrue(set(counts).issubset(NOTICE_LABELS))

    def test_unparseable_notice_is_kept(self):
        counts, others = summarize_notices(["其他提示", "a_b×3"])
        self.assertEqual((dict(counts), others), ({"a_b": 3}, ["其他提示"]))


class FilterPersistenceTests(AppTestCase):
    """比較條件只在競品比較庫顯示，值須跨頁、跨多次重跑保留。"""

    PAGES = ("總覽儀表板", "市場情報追蹤", "AI 分析與 RAG 助手")

    def filter_keys(self):
        return {item.key for kind in ("multiselect", "selectbox", "checkbox", "number_input", "text_input")
                for item in getattr(self.app, kind) if item.key and item.key.startswith("filter_")}

    def set_all(self):
        self.app.multiselect(key="filter_company_ids").set_value(["mock_company_001"]).run()
        self.app.selectbox(key="filter_payment_term_years").set_value(6).run()
        self.app.checkbox(key="filter_issue_age_enabled").check().run()
        self.app.number_input(key="filter_issue_age").set_value(41).run()
        self.app.text_input(key="filter_keyword").set_value("模擬").run()
        self.app.selectbox(key="filter_period_month").set_value("2026-09").run()
        return {"filter_company_ids": ["mock_company_001"], "filter_payment_term_years": 6,
                "filter_issue_age_enabled": True, "filter_issue_age": 41, "filter_keyword": "模擬",
                "filter_period_month": "2026-09"}

    def assert_state(self, expected):
        self.assertEqual({key: self.app.session_state[key] for key in expected}, expected)

    def test_values_survive_every_page_and_repeated_reruns(self):
        add_rate(self.dataset, "2026-09", 3.0)
        self.app.run()
        expected = self.set_all()
        self.assertEqual(self.filter_keys(), set(FILTER_DEFAULTS))
        for page in self.PAGES:
            self.switch_to(page)
            for _ in range(3):
                self.assertEqual(self.filter_keys(), set())
                self.assert_state(expected)
                self.app.run()
        self.switch_to("競品比較庫")
        self.assert_state(expected)
        self.assertEqual(self.app.number_input(key="filter_issue_age").value, 41)
        self.assertEqual(self.app.text_input(key="filter_keyword").value, "模擬")
        self.assertEqual(self.app.selectbox(key="filter_period_month").value, "2026-09")
        self.assertEqual(self.app.multiselect(key="filter_company_ids").value, ["mock_company_001"])

    def test_streamlit_cleanup_really_happens_and_is_restored(self):
        # 不重新指派時，測試環境確實會清除未渲染元件的 key；下一次執行由備份還原。
        self.app.text_input(key="filter_keyword").set_value("模擬").run()
        with patch("ui.common.sync_filter_state"):
            self.switch_to("總覽儀表板")
        self.assertNotIn("filter_keyword", self.app.session_state)
        self.app.run()
        self.assertEqual(self.app.session_state["filter_keyword"], "模擬")
        self.switch_to("競品比較庫")
        self.assertEqual(self.app.text_input(key="filter_keyword").value, "模擬")

    def test_returning_run_sends_values_to_browser(self):
        # 新建的瀏覽器元件只認 proto 的 set_value；停留在本頁的後續執行不重送，避免蓋掉輸入中的內容。
        self.app.text_input(key="filter_keyword").set_value("模擬").run()
        self.app.run()
        self.assertFalse(self.app.text_input(key="filter_keyword").proto.set_value)
        self.switch_to("總覽儀表板")
        self.app.run()
        self.switch_to("競品比較庫")
        widgets = [self.app.text_input(key="filter_keyword"), self.app.number_input(key="filter_issue_age"),
                   self.app.checkbox(key="filter_issue_age_enabled"), self.app.selectbox(key="filter_period_month"),
                   self.app.selectbox(key="filter_payment_term_years"), self.app.multiselect(key="filter_company_ids")]
        for widget in widgets:
            self.assertTrue(widget.proto.set_value, widget.key)
        self.assertEqual(widgets[0].proto.value, "模擬")

    def test_report_on_other_page_uses_hidden_filters(self):
        self.app.multiselect(key="filter_company_ids").set_value(["mock_company_001"]).run()
        self.app.multiselect(key="_comparison_product_ids").set_value(["mock_product_002"]).run()
        for page in self.PAGES:
            self.switch_to(page)
            self.app.run()
            self.app.button(key="report_prepare").click().run()
            self.assert_loaded()
            prepared = self.app.session_state["report_prepared"]
            self.assertEqual(prepared["counts"]["products"], 1)
            self.assertEqual(self.app.session_state["comparison_product_ids"], ["mock_product_002"])

    def test_dialog_on_other_page_keeps_filters(self):
        self.app.text_input(key="filter_keyword").set_value("模擬").run()
        self.switch_to("總覽儀表板")
        self.app.button(key="evidence_open_insight_mock_insight_001").click().run()
        self.app.button(key="evidence_close").click().run()
        self.assert_loaded()
        self.switch_to("競品比較庫")
        self.assertEqual(self.app.text_input(key="filter_keyword").value, "模擬")

    def test_reset_after_navigation_stays_reset(self):
        self.app.text_input(key="filter_keyword").set_value("模擬").run()
        self.switch_to("市場情報追蹤")
        self.switch_to("競品比較庫")
        next(item for item in self.app.button if item.label == "重設篩選").click().run()
        self.assertEqual(self.app.session_state["filter_keyword"], "")
        self.switch_to("總覽儀表板")
        self.app.run()
        self.switch_to("競品比較庫")
        self.assertEqual(self.app.text_input(key="filter_keyword").value, "")

    def test_snapshot_change_on_other_page_resets_filters(self):
        self.app.text_input(key="filter_keyword").set_value("模擬").run()
        self.app.multiselect(key="_comparison_product_ids").set_value(["mock_product_002"]).run()
        self.switch_to("總覽儀表板")
        self.dataset["dataset_id"] = "mock_next_snapshot"
        self.app.run()
        self.app.run()
        self.switch_to("競品比較庫")
        self.assertEqual(self.app.text_input(key="filter_keyword").value, "")
        self.assertEqual(self.app.session_state["comparison_product_ids"], [])


class Stage3PageTests(AppTestCase):
    def add_history(self):
        self.change = add_rate(self.dataset, "2026-09", 3.0, evidence_ids=["mock_evidence_001"])
        add_rate(self.dataset, "2026-09", 3.2, product=1)
        self.app.run()
        self.assert_loaded()

    def check_rate_dialog(self):
        self.app.button(key="evidence_open_rate_change_mock_rate_001").click().run()
        self.assert_loaded()
        context = self.app.session_state["evidence_dialog_context"]
        self.assertEqual((context["source_kind"], context["evidence_ids"]),
                         ("rate_change", ["mock_evidence_001", "mock_evidence_007"]))
        self.assertIn("AI 結論複核：不適用", self.messages("markdown"))
        self.assertEqual([item for item in self.app.error], [])
        self.app.button(key="evidence_close").click().run()
        self.assert_loaded()

    def test_single_period_shows_friendly_message(self):
        self.assertIn("只有 1 期宣告利率數值（2026-10）", self.messages("info"))
        self.assertEqual(len(self.app.get("vega_lite_chart")), 0)

    def test_comparison_chart_change_table_and_evidence(self):
        self.add_history()
        self.assertEqual(len(self.app.get("vega_lite_chart")), 1)
        self.assertIn("宣告利率非保證，可能調整", self.messages("caption"))
        table = next(item.value for item in self.app.dataframe if "月增減" in item.value)
        self.assertEqual(list(table["月增減"]), ["+0.10 個百分點"])
        self.check_rate_dialog()
        self.app.checkbox(key="comparison_rate_show_flat").check().run()
        table = next(item.value for item in self.app.dataframe if "月增減" in item.value)
        self.assertEqual(len(table), 2)
        # 縮小比較商品後，已不存在的異動選項不得殘留。
        self.app.selectbox(key="comparison_rate_choice").set_value("mock_rate_001").run()
        self.app.multiselect(key="_comparison_product_ids").set_value(["mock_product_002"]).run()
        self.assert_loaded()
        self.assertEqual(self.app.selectbox(key="comparison_rate_choice").value, "mock_rate_002")

    def test_side_by_side_follows_selection_and_hides_ids(self):
        self.app.multiselect(key="_comparison_product_ids").set_value(
            ["mock_product_002", "mock_product_001"]).run()
        table = next(item.value for item in self.app.table if "保險公司" in item.value.index)
        self.assertEqual(table.shape[1], 2)
        self.assertNotIn("mock_", table.to_csv())
        detail = next(item.value for item in self.app.dataframe if "利率紀錄 ID" in item.value)
        self.assertEqual(set(detail["商品 ID"]), {"mock_product_001", "mock_product_002"})

    def test_same_product_names_do_not_break_page(self):
        for item in self.dataset["products"]:
            item.update(product_name="模擬同名", company_name="模擬公司")
        self.add_history()
        self.assertEqual(len(next(item.value for item in self.app.table
                                  if "保險公司" in item.value.index).columns), 6)

    def test_no_news_pages_show_rate_changes_instead(self):
        self.dataset["news"] = []
        self.dataset["insights"] = []
        self.add_history()
        self.switch_to("市場情報追蹤")
        self.assertIn("未收錄新聞", self.messages("info"))
        self.assertEqual([item.key for item in self.app.text_input], [])
        self.assertNotIn("market_reset", [item.key for item in self.app.button])
        self.check_rate_dialog()
        self.switch_to("總覽儀表板")
        self.assertIn("目前沒有觀察資料", self.messages("info"))
        self.assertIn("宣告利率異動摘要", [item.value for item in self.app.subheader])
        self.assertNotIn("最新市場情報摘要", [item.value for item in self.app.subheader])
        self.check_rate_dialog()

    def test_news_pages_unchanged_when_news_exists(self):
        self.add_history()
        self.switch_to("市場情報追蹤")
        self.assertIn("_market_keyword", [item.key for item in self.app.text_input])
        self.assertEqual(len(self.app.get("vega_lite_chart")), 0)
        self.switch_to("總覽儀表板")
        self.assertIn("最新市場情報摘要", [item.value for item in self.app.subheader])
        self.assertNotIn("宣告利率異動摘要", [item.value for item in self.app.subheader])

    def test_notice_panel_shows_total_and_chinese_categories(self):
        notice = "快照 x 有 457 項待補／複核提示：evidence_incomplete×426, rate_provenance_incomplete×31"
        with patch("ui.common.load_dataset", side_effect=lambda *_: (
                warnings.warn(notice, DatasetWarning), self.dataset)[1]):
            self.app.run()
        self.assert_loaded()
        self.assertIn("資料說明與待補提示（457 項）", [item.label for item in self.app.expander])
        table = next(item.value for item in self.app.table if "筆數" in item.value)
        self.assertEqual(list(table["筆數"]), [426, 31])
        self.assertEqual(list(table["分類"]), [NOTICE_LABELS["evidence_incomplete"],
                                               NOTICE_LABELS["rate_provenance_incomplete"]])


if __name__ == "__main__":
    unittest.main()
