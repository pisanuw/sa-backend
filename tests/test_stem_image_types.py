"""Charts and described images as STEM image rows (POST and PUT /flowcharts), next to circuits.

Each kind keeps its own json_data shape, checked on save, and a row cannot change between kinds.
Runs against a throwaway SQLite file with dev auth; never touches a real database.
    .venv/bin/python -m unittest tests.test_stem_image_types -v
"""
import json
import os
import tempfile
import unittest

_tmp = tempfile.mkdtemp()
os.environ["AUTH_MODE"] = "dev"
os.environ["AUTO_CREATE_TABLES"] = "1"
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.sqlite"
os.environ.pop("K_SERVICE", None)

from backend.app_factory import create_app  # noqa: E402
from backend.chart_validation import ChartValidationError, clean_chart_json  # noqa: E402
from backend.guest import validate_payload  # noqa: E402

DATASET = {
    "name": "months.csv",
    "columns": ["month", "temp_c"],
    "rows": [{"month": "Jan", "temp_c": 3}, {"month": "Feb", "temp_c": 5}],
}
CHART = {"dataset": DATASET, "config": {"preset": "bar", "valueColumn": "temp_c", "categoryColumn": "month"}}
FLOWCHART = {"nodes": [{"id": "a", "label": "Start"}], "edges": []}


class ChartJsonTests(unittest.TestCase):
    def test_keeps_the_table_the_settings_and_a_good_spec(self):
        out = clean_chart_json({**CHART, "spec": {"mark": "bar"}})
        self.assertEqual(sorted(out), ["config", "dataset", "spec"])
        self.assertEqual(out["config"]["valueColumn"], "temp_c")

    def test_no_spec_means_no_spec_key(self):
        self.assertNotIn("spec", clean_chart_json(CHART))

    def test_a_column_the_data_lacks_is_dropped_from_the_settings(self):
        out = clean_chart_json({"dataset": DATASET, "config": {"valueColumn": "nope"}})
        self.assertIsNone(out["config"]["valueColumn"])

    def test_accepts_json_text(self):
        self.assertEqual(clean_chart_json(json.dumps(CHART))["dataset"]["columns"], ["month", "temp_c"])

    def test_refuses_what_is_not_a_chart(self):
        for bad in (None, [], "not json", {"nodes": [], "edges": []}, {"dataset": {"columns": ["a"], "rows": []}}):
            with self.subTest(str(bad)[:30]), self.assertRaises(ChartValidationError):
                clean_chart_json(bad)

    def test_refuses_a_spec_that_could_fetch_something(self):
        with self.assertRaises(ChartValidationError):
            clean_chart_json({**CHART, "spec": {"mark": "bar", "data": {"url": "https://example.com/x.csv"}}})


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.c = cls.app.test_client()
        assert cls.app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:///")

    def post(self, kind, json_data, **extra):
        return self.c.post("/flowcharts", json={"flowchart_type": kind, "json_data": json_data, "title": "T", **extra})

    def made(self, kind, json_data, **extra):
        r = self.post(kind, json_data, **extra)
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        return r.get_json()

    def stored(self, flowchart_id):
        r = self.c.get(f"/get/{flowchart_id}")
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    # ---- charts ---------------------------------------------------------------------------

    def test_a_chart_is_saved_with_its_alt_text_description_and_sharing(self):
        d = self.made("chart", CHART, short_alt="Bar chart of monthly temperature.",
                      summary="Jan is 3, Feb is 5.", sharing="link")
        row = self.stored(d["flowchart_id"])
        self.assertEqual(row["flowchart_type"], "chart")
        self.assertEqual(row["json_data"]["dataset"]["rows"][1]["temp_c"], 5)
        self.assertEqual(row["short_alt"], "Bar chart of monthly temperature.")
        self.assertEqual(row["summary"], "Jan is 3, Feb is 5.")
        self.assertTrue(row["public_slug"])

    def test_a_shared_chart_is_served_on_the_public_page_like_any_image(self):
        d = self.made("chart", CHART, sharing="link")
        r = self.c.get(f"/p/{self.stored(d['flowchart_id'])['public_slug']}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["flowchart_type"], "chart")

    def test_a_chart_with_a_bad_table_is_refused_and_nothing_is_saved(self):
        r = self.post("chart", {"dataset": {"columns": ["a"], "rows": []}, "config": {}})
        self.assertEqual(r.status_code, 400)
        self.assertIn("The chart can't be saved", r.get_json()["error"])

    def test_a_chart_cannot_carry_flowchart_data(self):
        self.assertEqual(self.post("chart", FLOWCHART).status_code, 400)

    def test_a_chart_update_is_checked_and_a_refused_one_changes_nothing(self):
        d = self.made("chart", CHART)
        bad = self.c.put(f"/flowcharts/{d['flowchart_id']}", json={"json_data": {"dataset": {}}})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.stored(d["flowchart_id"])["json_data"]["dataset"]["name"], "months.csv")
        newer = {"dataset": {**DATASET, "name": "new.csv"}, "config": CHART["config"]}
        ok = self.c.put(f"/flowcharts/{d['flowchart_id']}", json={"json_data": newer})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.stored(d["flowchart_id"])["json_data"]["dataset"]["name"], "new.csv")

    # ---- described images ----------------------------------------------------------------

    def test_a_described_image_keeps_only_its_text(self):
        d = self.made("described", {"anything": "ignored"}, short_alt="A cell.", summary="Long text.")
        row = self.stored(d["flowchart_id"])
        self.assertEqual(row["json_data"], {})
        self.assertEqual((row["short_alt"], row["summary"]), ("A cell.", "Long text."))

    def test_a_described_update_cannot_add_structure(self):
        d = self.made("described", {})
        self.c.put(f"/flowcharts/{d['flowchart_id']}", json={"json_data": {"nodes": [1]}})
        self.assertEqual(self.stored(d["flowchart_id"])["json_data"], {})

    # ---- listing ---------------------------------------------------------------------------

    def test_a_public_chart_and_described_image_are_listed_in_browse_without_their_data(self):
        chart = self.made("chart", CHART, sharing="public", title="Browse chart")
        described = self.made("described", {}, sharing="public", title="Browse described", short_alt="A cell.")
        private = self.made("chart", CHART, sharing="private", title="Hidden chart")
        listed = {r["title"]: r for r in self.c.get("/repo").get_json()}
        self.assertEqual(listed["Browse chart"]["flowchart_type"], "chart")
        self.assertEqual(listed["Browse described"]["flowchart_type"], "described")
        self.assertNotIn("json_data", listed["Browse chart"])
        self.assertNotIn("Hidden chart", listed)
        self.assertTrue(chart["flowchart_id"] and described["flowchart_id"] and private["flowchart_id"])

    # ---- a kind is for life --------------------------------------------------------------

    def test_a_row_cannot_change_between_kinds(self):
        chart = self.made("chart", CHART)["flowchart_id"]
        described = self.made("described", {})["flowchart_id"]
        flow = self.made("flowchart", FLOWCHART)["flowchart_id"]
        cases = [
            (chart, "flowchart"), (chart, "described"), (chart, "circuit"),
            (described, "flowchart"), (described, "chart"),
            (flow, "chart"), (flow, "described"), (flow, "circuit"),
        ]
        for fid, new in cases:
            with self.subTest(f"{self.stored(fid)['flowchart_type']} -> {new}"):
                r = self.c.put(f"/flowcharts/{fid}", json={"flowchart_type": new})
                self.assertEqual(r.status_code, 400, r.get_data(as_text=True))

    def test_staying_the_same_kind_and_ordinary_changes_are_still_fine(self):
        chart = self.made("chart", CHART)["flowchart_id"]
        flow = self.made("flowchart", FLOWCHART)["flowchart_id"]
        self.assertEqual(self.c.put(f"/flowcharts/{chart}", json={"flowchart_type": "chart"}).status_code, 200)
        self.assertEqual(self.c.put(f"/flowcharts/{flow}", json={"flowchart_type": "tree"}).status_code, 200)

    def test_the_circuit_messages_are_unchanged(self):
        flow = self.made("flowchart", FLOWCHART)["flowchart_id"]
        r = self.c.put(f"/flowcharts/{flow}", json={"flowchart_type": "circuit"})
        self.assertIn("create a new circuit instead", r.get_json()["error"])

    def test_the_type_must_be_short_text(self):
        for bad in (["chart"], "x" * 17, ""):
            with self.subTest(str(bad)):
                self.assertEqual(self.post(bad, FLOWCHART).status_code, 400)

    # ---- guests ---------------------------------------------------------------------------

    def test_guests_cannot_save_charts_or_described_images(self):
        for kind in ("chart", "described"):
            clean, err = validate_payload({"json_data": FLOWCHART, "flowchart_type": kind})
            self.assertIsNone(clean)
            self.assertIn("Sign in", err)
        clean, err = validate_payload({"json_data": FLOWCHART, "flowchart_type": "tree"})
        self.assertIsNone(err)


if __name__ == "__main__":
    unittest.main()
