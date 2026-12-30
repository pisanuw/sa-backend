"""Circuit jobs end to end: read an image, change a circuit in words, preview an edit.

Uses the offline mock model (CIRCUITS_MOCK=1) and runs jobs inline, against a throwaway SQLite file
with dev auth; never touches a real database or an AI model.
    .venv/bin/python -m unittest tests.test_circuit_jobs -v
"""
import datetime
import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ["AUTH_MODE"] = "dev"
os.environ["AUTO_CREATE_TABLES"] = "1"
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/circuit_jobs.sqlite"
os.environ.pop("K_SERVICE", None)
os.environ["CIRCUITS_RENDER"] = "off"

# The job runner imports the flowchart image pipeline (Google Vision, YOLO) when it loads. Circuit
# jobs never use it, so stand in for it where it can't load (no credentials or ML stack here).
try:
    import backend.pipeline.pipeline2  # noqa: F401
except Exception:
    _stub = types.ModuleType("backend.pipeline.pipeline2")

    def _unavailable(*args, **kwargs):
        raise RuntimeError("The flowchart image pipeline is not available in these tests")

    _stub.process_image = _unavailable
    sys.modules["backend.pipeline.pipeline2"] = _stub

from PIL import Image  # noqa: E402

from backend.app_factory import create_app  # noqa: E402
from backend.circuits.model import MockProvider, ProviderError  # noqa: E402
from backend.db import db  # noqa: E402
from backend.models import Flowchart, Job  # noqa: E402
from tests import circuit_fixtures as fx  # noqa: E402


def png_bytes(size=(200, 120)):
    img = Image.new("RGB", size, "white")
    for x in range(40, 160):
        img.putpixel((x, 60), (0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _EditingProvider(MockProvider):
    """Mock model that 'applies' any change by returning a full adder."""

    def edit_netlist(self, system, user_text):
        return fx.full_adder()


class _Env:
    def __init__(self, **values):
        self.values = values
        self.saved = {}

    def __enter__(self):
        for k, v in self.values.items():
            self.saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class CircuitJobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.c = cls.app.test_client()
        assert cls.app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:///")  # never a real database

    def setUp(self):
        with self.app.app_context():  # allowances are counted from job rows
            Job.query.delete()
            db.session.commit()
        self.env = _Env(CIRCUITS_MOCK="1", RUN_JOBS_INLINE="1")
        self.env.__enter__()

    def tearDown(self):
        self.env.__exit__()

    # --- helpers -------------------------------------------------------------------------

    def upload(self, data=None, mime="image/png", name="circuit.png"):
        data = png_bytes() if data is None else data
        return self.c.post(
            "/jobs/process-circuit",
            data={"file": (io.BytesIO(data), name, mime)},
            content_type="multipart/form-data",
        )

    def job(self, job_id):
        r = self.c.get(f"/jobs/{job_id}")
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def read_circuit(self):
        r = self.upload()
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        j = self.job(r.get_json()["job_id"])
        self.assertEqual(j["status"], "done", j)
        return j["result"]

    def save(self, result):
        body = {k: result[k] for k in ("json_data", "title", "summary", "short_alt")}
        r = self.c.post("/flowcharts", json={**body, "flowchart_type": "circuit"})
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        return r.get_json()["flowchart_id"]

    # --- options -------------------------------------------------------------------------

    def test_options_report_what_is_available(self):
        d = self.c.get("/circuits/options").get_json()
        self.assertTrue(d["available"])
        self.assertEqual(d["model"], "mock-half-adder")
        self.assertFalse(d["render"])
        self.assertIn("AND", d["types"])
        self.assertIn("MUX", d["types"])
        self.assertGreater(d["max_image_bytes"], 0)

    def test_options_without_a_model(self):
        with _Env(CIRCUITS_MOCK=None, ACCESSFLOW_OPENROUTER_API_KEY=None):
            d = self.c.get("/circuits/options").get_json()
        self.assertFalse(d["available"])

    # --- reading an image ------------------------------------------------------------------

    def test_read_an_image_into_a_circuit_and_save_it(self):
        result = self.read_circuit()
        self.assertEqual(result["title"], "Half adder")
        self.assertIn("## Purpose", result["summary"])
        self.assertTrue(result["short_alt"])
        self.assertEqual(set(result["long_description_sections"]),
                         {"purpose", "structure", "keyComponents", "traversal", "mainTakeaway"})
        self.assertEqual(result["json_data"]["circuit"]["netlist"]["inputs"], ["A", "B"])
        self.assertNotIn("image_data_url", json.dumps(result))
        fid = self.save(result)
        r = self.c.get(f"/get/{fid}")
        self.assertEqual(r.get_json()["flowchart_type"], "circuit")

    def test_the_uploaded_image_is_not_kept(self):
        r = self.upload()
        with self.app.app_context():
            job = db.session.get(Job, r.get_json()["job_id"])
            self.assertEqual(job.payload, "{}")

    def test_upload_checks(self):
        self.assertEqual(self.c.post("/jobs/process-circuit").status_code, 400)
        self.assertEqual(self.upload(mime="application/pdf", name="x.pdf").status_code, 400)
        self.assertEqual(self.upload(data=b"").status_code, 400)
        with _Env(MAX_CIRCUIT_IMAGE_BYTES="100"):
            self.assertEqual(self.upload().status_code, 413)

    def test_an_unreadable_image_fails_with_a_message(self):
        r = self.upload(data=b"not an image at all")
        j = self.job(r.get_json()["job_id"])
        self.assertEqual(j["status"], "failed")
        self.assertIn("not a readable image", j["error"])

    def test_a_huge_bitmap_is_refused(self):
        with mock.patch("backend.circuits.preprocess.MAX_PIXELS", 1000):
            r = self.upload()
        j = self.job(r.get_json()["job_id"])
        self.assertEqual(j["status"], "failed")
        self.assertIn("too many pixels", j["error"])

    def test_no_model_configured_fails_the_job_with_a_message(self):
        with _Env(CIRCUITS_MOCK=None, ACCESSFLOW_OPENROUTER_API_KEY=None):
            r = self.upload()
        j = self.job(r.get_json()["job_id"])
        self.assertEqual(j["status"], "failed")
        self.assertIn("No AI model", j["error"])

    def test_hourly_allowance(self):
        with _Env(CIRCUIT_JOBS_PER_HOUR="1"):
            self.assertEqual(self.upload().status_code, 201)
            self.assertEqual(self.upload().status_code, 429)

    def add_job(self, job_type, owner="dev-user", minutes_ago=0):
        """A job row as another instance would have written it."""
        with self.app.app_context():
            when = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(minutes=minutes_ago)
            db.session.add(Job(type=job_type, payload="{}", status="done", owner_id=owner, created_at=when))
            db.session.commit()

    def test_allowance_counts_job_rows_from_every_instance(self):
        self.add_job("edit_circuit")  # changing and reading share the allowance
        with _Env(CIRCUIT_JOBS_PER_HOUR="2"):
            self.assertEqual(self.upload().status_code, 201)
            self.assertEqual(self.upload().status_code, 429)

    def test_allowance_ignores_old_jobs_other_people_and_other_types(self):
        self.add_job("process_circuit", minutes_ago=61)
        self.add_job("process_circuit", owner="someone-else")
        self.add_job("process_upload")
        with _Env(CIRCUIT_JOBS_PER_HOUR="1"):
            self.assertEqual(self.upload().status_code, 201)

    def test_a_failed_read_keeps_no_copy_of_the_image(self):
        from backend.circuits.pipeline import PipelineError

        failures = [mock.patch("backend.circuits.jobs.run_pipeline", side_effect=PipelineError("Could not read it.")),
                    mock.patch("backend.circuits.jobs.run_pipeline", side_effect=RuntimeError("unexpected"))]
        for failure in failures:
            with self.subTest(failure=failure), failure, mock.patch("backend.jobs.worker.log"):  # quiet
                job_id = self.upload().get_json()["job_id"]
            self.assertEqual(self.job(job_id)["status"], "failed")
            with self.app.app_context():
                self.assertEqual(db.session.get(Job, job_id).payload, "{}")

    def test_an_unexpected_error_is_logged_not_shown(self):
        secret = RuntimeError("connect to postgres://user:pw@db/internal failed")
        with mock.patch("backend.circuits.jobs.run_pipeline", side_effect=secret), \
                self.assertLogs("backend.jobs.worker", level="ERROR") as logs:
            r = self.upload()
        j = self.job(r.get_json()["job_id"])
        self.assertEqual(j["status"], "failed")
        self.assertEqual(j["error"], "Reading the circuit failed. Please try again, or enter the circuit by hand.")
        self.assertIn("postgres://", "\n".join(logs.output))  # the details stay in the server log

    # --- changing a circuit in words ------------------------------------------------------

    def test_change_a_saved_circuit_in_words(self):
        fid = self.save(self.read_circuit())
        with mock.patch("backend.circuits.jobs.get_provider", return_value=_EditingProvider()):
            r = self.c.post(f"/flowcharts/{fid}/circuit/edit", json={"instruction": "add a carry in"})
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        j = self.job(r.get_json()["job_id"])
        self.assertEqual(j["status"], "done", j)
        self.assertEqual(j["result"]["json_data"]["circuit"]["netlist"]["inputs"], ["A", "B", "Cin"])
        self.assertEqual(j["result"]["json_data"]["circuit"]["meta"]["edited"], "prompt")
        self.assertEqual(j["result"]["flowchart_id"], fid)
        # Nothing is saved until the person saves it.
        saved = self.c.get(f"/get/{fid}").get_json()["json_data"]
        self.assertEqual(saved["circuit"]["netlist"]["inputs"], ["A", "B"])

    def test_an_unexpected_error_while_changing_is_logged_not_shown(self):
        fid = self.save(self.read_circuit())
        with mock.patch("backend.circuits.jobs.edit_from_prompt", side_effect=KeyError("internal_field")), \
                self.assertLogs("backend.jobs.worker", level="ERROR"):
            r = self.c.post(f"/flowcharts/{fid}/circuit/edit", json={"instruction": "add a carry in"})
        j = self.job(r.get_json()["job_id"])
        self.assertEqual(j["status"], "failed")
        self.assertNotIn("internal_field", j["error"])
        self.assertIn("Changing the circuit failed", j["error"])

    def test_change_uses_the_unsaved_netlist_when_sent(self):
        fid = self.save(self.read_circuit())
        seen = {}

        class Spy(_EditingProvider):
            def edit_netlist(self, system, user_text):
                seen["text"] = user_text
                return super().edit_netlist(system, user_text)

        unsaved = fx.make_netlist(["X", "Y"], [("G1", "OR", ["X", "Y"])], [("Z", "G1")]).model_dump(mode="json")
        with mock.patch("backend.circuits.jobs.get_provider", return_value=Spy()):
            r = self.c.post(f"/flowcharts/{fid}/circuit/edit", json={"instruction": "x", "netlist": unsaved})
        self.assertEqual(r.status_code, 201)
        self.assertIn('"X"', seen["text"])

    def test_change_failures_are_readable(self):
        fid = self.save(self.read_circuit())
        # The mock model can't read words, so the job fails with its message.
        r = self.c.post(f"/flowcharts/{fid}/circuit/edit", json={"instruction": "make G2 an OR gate"})
        j = self.job(r.get_json()["job_id"])
        self.assertEqual(j["status"], "failed")
        self.assertIn("cannot apply changes described in words", j["error"])

    def test_change_checks(self):
        fid = self.save(self.read_circuit())
        self.assertEqual(self.c.post(f"/flowcharts/{fid}/circuit/edit", json={}).status_code, 400)
        self.assertEqual(
            self.c.post(f"/flowcharts/{fid}/circuit/edit", json={"instruction": "x" * 5000}).status_code, 400)
        bad = fx.half_adder().model_dump(mode="json")
        bad["gates"][0]["inputs"] = ["A", "NOPE"]
        r = self.c.post(f"/flowcharts/{fid}/circuit/edit", json={"instruction": "x", "netlist": bad})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.get_json()["problems"])

        other = self.c.post("/flowcharts", json={"json_data": {"nodes": [], "edges": []}, "flowchart_type": "flowchart"})
        oid = other.get_json()["flowchart_id"]
        self.assertEqual(self.c.post(f"/flowcharts/{oid}/circuit/edit", json={"instruction": "x"}).status_code, 400)
        self.assertEqual(self.c.post("/flowcharts/nope/circuit/edit", json={"instruction": "x"}).status_code, 404)

    def test_someone_elses_circuit_is_not_found(self):
        with self.app.app_context():
            row = Flowchart(flowchart_id="theirs", owner_id="someone-else", json_data="{}", flowchart_type="circuit")
            db.session.add(row)
            db.session.commit()
        r = self.c.post("/flowcharts/theirs/circuit/edit", json={"instruction": "x"})
        self.assertEqual(r.status_code, 404)

    # --- preview -------------------------------------------------------------------------

    def test_preview_rebuilds_views_without_saving_or_rendering(self):
        jd = {"circuit": {"netlist": fx.full_adder().model_dump(mode="json")}}
        r = self.c.post("/circuits/preview", json={"json_data": jd})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        c = r.get_json()["json_data"]["circuit"]
        self.assertTrue(c["tactile"]["schematic_svg"].startswith("<svg"))
        self.assertFalse(c["render"]["available"])
        self.assertIn("saved", c["render"]["error"])

    def test_preview_reports_problems(self):
        bad = fx.half_adder().model_dump(mode="json")
        bad["outputs"][0]["source"] = "NOPE"
        r = self.c.post("/circuits/preview", json={"json_data": {"circuit": {"netlist": bad}}})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.get_json()["problems"])


if __name__ == "__main__":
    unittest.main()
