"""Offline checks for the shared CatBoost raw input contract."""
from io import BytesIO
import unittest

import pandas as pd

from v3.ann_agents.catboost_input import prepare_features, read_workbook


class CatBoostInputTests(unittest.TestCase):
    def test_workbook_round_trip(self):
        source = pd.DataFrame({"channel": [12, None, 18], "sales": [5, None, 9], "target": [1, 0, 1]})
        workbook = BytesIO()
        source.to_excel(workbook, index=False)
        workbook.seek(0)
        result = prepare_features(pd.read_excel(workbook), ["sales"], ["channel"])
        self.assertEqual(result.columns.tolist(), ["sales", "channel"])
        self.assertEqual(result["channel"].tolist(), ["value:12", "missing:", "value:18"])
        self.assertTrue(pd.isna(result.loc[1, "sales"]))

    def test_new_and_literal_categories(self):
        frame = pd.DataFrame({"channel": ["missing:", None, "012", "新门店"]}, index=[4, 8, 10, 17])
        result = prepare_features(frame, [], ["channel"])
        self.assertEqual(result["channel"].tolist(), ["value:missing:", "missing:", "value:012", "value:新门店"])
        self.assertTrue(result.index.equals(frame.index))

    def test_invalid_schema_and_input(self):
        frame = pd.DataFrame({"amount": ["unknown"]})
        with self.assertRaises(KeyError):
            prepare_features(frame, ["missing"], [])
        with self.assertRaises(ValueError):
            prepare_features(frame, ["amount"], ["amount"])
        with self.assertRaises(ValueError):
            prepare_features(frame, ["amount"], [])

    def test_boolean_category_is_distinct_from_numeric(self):
        frame = pd.DataFrame({"code": [True, 1, False, 0]}, dtype=object)
        self.assertEqual(prepare_features(frame, [], ["code"])["code"].tolist(),
                         ["value:True", "value:1", "value:False", "value:0"])

    def test_text_codes_survive_excel_inference(self):
        workbook = BytesIO()
        pd.DataFrame({"code": ["012", "12", None, "001"], "region": ["NA", None, "N/A", "web"]}).to_excel(workbook, index=False)
        workbook.seek(0)
        raw = prepare_features(read_workbook(workbook), [], ["code", "region"])
        self.assertEqual(raw["code"].tolist(), ["value:012", "value:12", "missing:", "value:001"])
        self.assertEqual(raw["region"].tolist(), ["value:NA", "missing:", "value:N/A", "value:web"])


if __name__ == "__main__":
    unittest.main()
