"""Circuits saved as a STEM image type: the server rebuilds every view from the netlist.

Runs against a throwaway SQLite file with dev auth; never touches a real database.
    .venv/bin/python -m unittest tests.test_circuit_type -v
"""
import json
import os
import tempfile
import unittest

_tmp = tempfile.mkdtemp()
os.environ["AUTH_MODE"] = "dev"
os.environ["AUTO_CREATE_TABLES"] = "1"
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/circuit_type.sqlite"
os.environ.pop("K_SERVICE", None)
os.environ["CIRCUITS_RENDER"] = "off"  # no TeX engine in tests

from backend import guest as guest_mod  # noqa: E402
from backend.app_factory import create_app  # noqa: E402
from tests import circuit_fixtures as fx  # noqa: E402


def circuit_body(netlist=None, **extra):
    netlist = netlist or fx.half_adder()
    return {
        "json_data": {"nodes": [], "edges": [], "circuit": {"netlist": netlist.model_dump(mode="json")}},
        "title": "Half adder",
        "summary": "## Purpose\nAdds two bits.",
        "flowchart_type": "circuit",
        **extra,
    }


class CircuitTypeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.c = cls.app.test_client()
        assert cls.app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:///")  # never a real database

    def create(self, body):
        r = self.c.post("/flowcharts", json=body)
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        return r.get_json()["flowchart_id"]

    def stored(self, fid):
        r = self.c.get(f"/get/{fid}")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        d = r.get_json()
        jd = d["json_data"]
        return d, (json.loads(jd) if isinstance(jd, str) else jd)

    def test_create_rebuilds_every_view(self):
        fid = self.create(circuit_body())
        d, jd = self.stored(fid)
        self.assertEqual(d["flowchart_type"], "circuit")
        c = jd["circuit"]
        for key in ("netlist", "ir", "validation", "logic", "latex", "tactile", "render", "description", "meta"):
            self.assertIn(key, c)
        self.assertTrue(c["tactile"]["schematic_svg"].startswith("<svg"))
        self.assertIn("circuitikz", c["latex"]["document"])
        # The flowchart projection lets the existing list and navigable views show something.
        self.assertTrue(jd["nodes"])
        self.assertTrue(jd["edges"])

    def test_tampered_views_are_overwritten_on_save(self):
        fid = self.create(circuit_body())
        _, jd = self.stored(fid)
        jd["circuit"]["tactile"]["schematic_svg"] = "<svg><script>alert(1)</script></svg>"
        jd["circuit"]["latex"]["document"] = "\\input{/etc/passwd}"
        r = self.c.put(f"/flowcharts/{fid}", json={"json_data": jd})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        _, after = self.stored(fid)
        self.assertNotIn("script", after["circuit"]["tactile"]["schematic_svg"])
        self.assertNotIn("/etc/passwd", after["circuit"]["latex"]["document"])

    def test_edited_netlist_changes_the_views(self):
        fid = self.create(circuit_body())
        _, before = self.stored(fid)
        jd = {"circuit": {"netlist": fx.full_adder().model_dump(mode="json")}}
        r = self.c.put(f"/flowcharts/{fid}", json={"json_data": jd})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        _, after = self.stored(fid)
        self.assertEqual(after["circuit"]["netlist"]["inputs"], ["A", "B", "Cin"])
        self.assertNotEqual(before["circuit"]["logic"], after["circuit"]["logic"])

    def test_json_data_sent_as_a_string_is_accepted(self):
        fid = self.create(circuit_body())
        jd = json.dumps({"circuit": {"netlist": fx.half_adder().model_dump(mode="json")}})
        r = self.c.put(f"/flowcharts/{fid}", json={"json_data": jd})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))

    def test_bad_netlist_is_a_400_with_problems(self):
        body = circuit_body()
        body["json_data"]["circuit"]["netlist"]["gates"][0]["inputs"] = ["A", "NOPE"]
        r = self.c.post("/flowcharts", json=body)
        self.assertEqual(r.status_code, 400)
        d = r.get_json()
        self.assertTrue(d["problems"])
        self.assertIn("error", d)

    def test_missing_circuit_is_a_400(self):
        r = self.c.post("/flowcharts", json={"json_data": {"nodes": [], "edges": []}, "flowchart_type": "circuit"})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.get_json()["problems"])

    def test_a_circuit_cannot_change_type(self):
        fid = self.create(circuit_body())
        r = self.c.put(f"/flowcharts/{fid}", json={"flowchart_type": "flowchart"})
        self.assertEqual(r.status_code, 400)
        d, _ = self.stored(fid)
        self.assertEqual(d["flowchart_type"], "circuit")

    def test_an_image_cannot_become_a_circuit(self):
        r = self.c.post("/flowcharts", json={"json_data": {"nodes": [], "edges": []}, "flowchart_type": "flowchart"})
        fid = r.get_json()["flowchart_id"]
        r = self.c.put(f"/flowcharts/{fid}", json={"flowchart_type": "circuit"})
        self.assertEqual(r.status_code, 400)

    def test_other_fields_save_without_touching_the_circuit(self):
        fid = self.create(circuit_body())
        _, before = self.stored(fid)
        r = self.c.put(f"/flowcharts/{fid}", json={"title": "Renamed", "flowchart_type": "circuit"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        d, after = self.stored(fid)
        self.assertEqual(d["title"], "Renamed")
        self.assertEqual(before, after)

    def test_update_of_a_missing_row_is_a_404(self):
        r = self.c.put("/flowcharts/does-not-exist", json={"title": "x"})
        self.assertEqual(r.status_code, 404)

    def test_guests_cannot_save_circuits(self):
        guest_mod.limiter.reset()
        body = circuit_body()
        r = self.c.put("/guest/image", json=body, headers={"X-Guest-Token": "c" * 40})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Sign in", r.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
