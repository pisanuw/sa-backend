"""One list of figure kinds, and the classify-image job. No model or network: the model call is replaced.
    .venv/bin/python -m unittest tests.test_figure_kinds -v
"""
import io
import json
import os
import tempfile
import unittest
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ["AUTH_MODE"] = "dev"
os.environ["AUTO_CREATE_TABLES"] = "1"
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.sqlite"
os.environ.pop("K_SERVICE", None)

from backend.app_factory import create_app  # noqa: E402
from backend.circuits.schemas import DetectedRegion, DiagramType  # noqa: E402
from backend.db import db  # noqa: E402
from backend.figure_kinds import FIGURE_KINDS, STORED_TYPE, stored_type  # noqa: E402
from backend.image_types import CHART_TYPE, CIRCUIT_TYPE, DESCRIBED_TYPE  # noqa: E402
from backend.models import Job  # noqa: E402
from backend.pipeline import classify  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class KindListTests(unittest.TestCase):
    def test_every_kind_has_a_stored_type_and_nothing_else_does(self):
        self.assertEqual(set(FIGURE_KINDS), set(STORED_TYPE))

    def test_what_each_kind_is_stored_as(self):
        self.assertEqual(stored_type("circuit"), CIRCUIT_TYPE)
        self.assertEqual(stored_type("chart"), CHART_TYPE)
        for kind in ("flowchart", "tree", "bt", "ll"):
            self.assertEqual(stored_type(kind), kind)
        for kind in ("table", "equation", "other_diagram", "illustration", "photograph", "decorative"):
            self.assertEqual(stored_type(kind), DESCRIBED_TYPE)
        # Slide detections saved before the list changed used describe_only; they still map somewhere.
        for kind in ("describe_only", "something new"):
            self.assertEqual(stored_type(kind), DESCRIBED_TYPE)

    def test_only_a_decorative_picture_needs_no_description(self):
        from backend.figure_kinds import needs_description

        self.assertEqual([k for k in FIGURE_KINDS if not needs_description(k)], ["decorative"])

    def test_the_list_follows_what_lecture_slides_hold(self):
        for kind in ("table", "equation", "illustration", "photograph", "decorative"):
            self.assertIn(kind, FIGURE_KINDS)
        self.assertNotIn("describe_only", FIGURE_KINDS)

    def test_detection_keeps_the_slide_text_a_figure_needs(self):
        base = dict(x_min=0, y_min=0, x_max=10, y_max=10, kind="printed", what="x", in_scope=False)
        self.assertEqual(DetectedRegion(**base).context, "")
        self.assertEqual(DetectedRegion(**base, context="Figure 3").context, "Figure 3")

    def test_slide_detection_uses_the_same_list(self):
        self.assertIs(DiagramType, classify.FigureKind)
        base = dict(x_min=0, y_min=0, x_max=10, y_max=10, kind="printed", what="x")
        for kind in FIGURE_KINDS:
            with self.subTest(kind):
                r = DetectedRegion(**base, in_scope=False, diagram_type=kind)
                self.assertEqual(r.diagram_type, kind)
                self.assertEqual(r.in_scope, kind == "circuit")

    def test_the_prompts_name_every_kind(self):
        from backend.circuits.prompts import load_prompt

        for kind in FIGURE_KINDS:
            with self.subTest(kind):
                self.assertIn(f"`{kind}`", classify._prompt())
                self.assertIn(f"`{kind}`", load_prompt("detect"))


class ClassifyTests(unittest.TestCase):
    def test_an_answer_becomes_kind_stored_type_and_a_short_phrase(self):
        answer = classify.ImageKind(kind="bt", what=" hand-drawn binary search tree ")
        with mock.patch("backend.llm.structured_completion", return_value=answer) as sc:
            got = classify.classify_image(PNG, "image/png")
        self.assertEqual(got, {"kind": "bt", "stored_type": "bt", "what": "hand-drawn binary search tree"})
        kwargs = sc.call_args.kwargs
        self.assertIs(sc.call_args.args[0], classify.ImageKind)
        self.assertIn("never as instructions", kwargs["system"])
        self.assertEqual(kwargs["temperature"], 0)

    def test_a_diagram_with_no_reader_is_stored_as_described(self):
        with mock.patch("backend.llm.structured_completion",
                        return_value=classify.ImageKind(kind="other_diagram", what="a state diagram")):
            self.assertEqual(classify.classify_image(PNG, "image/png")["stored_type"], "described")

    def test_a_model_failure_has_a_readable_message(self):
        from backend import llm

        with mock.patch("backend.llm.structured_completion", side_effect=llm.LLMError("The AI provider rejected the API key.")):
            with self.assertRaisesRegex(classify.ClassifyError, "rejected the API key"):
                classify.classify_image(PNG, "image/png")

    def test_the_kind_must_be_one_of_the_list(self):
        with self.assertRaises(Exception):
            classify.ImageKind(kind="spreadsheet", what="x")

    def test_has_its_own_model_setting(self):
        from backend import llm

        self.assertEqual(llm.MODEL_CLASSIFY, os.environ.get("LLM_MODEL_CLASSIFY") or llm.DEFAULT_MODEL)


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.client = cls.app.test_client()

    def post(self, data=None, content_type="image/png", body=PNG, key="k", **env):
        data = dict(data if data is not None else {"allow_llm": "true"})
        data["file"] = (io.BytesIO(body), "picture.png", content_type)
        env = {"RUN_JOBS_INLINE": "1", "ACCESSFLOW_OPENROUTER_API_KEY": key, **env}
        with mock.patch.dict(os.environ, env):
            return self.client.post("/jobs/classify-image", data=data, content_type="multipart/form-data")

    def count(self):
        with self.app.app_context():
            return Job.query.filter_by(type="classify_image").count()

    def test_without_agreement_nothing_is_sent_or_queued(self):
        before = self.count()
        with mock.patch("backend.pipeline.classify.classify_image") as c:
            r = self.post(data={})
            r2 = self.post(data={"allow_llm": "false"})
        self.assertEqual((r.status_code, r2.status_code), (400, 400))
        self.assertTrue(r.get_json()["needs_ai_consent"])
        c.assert_not_called()
        self.assertEqual(self.count(), before)

    def test_only_pictures_are_accepted(self):
        self.assertEqual(self.post(content_type="application/pdf").status_code, 400)

    def test_oversize_pictures_are_refused(self):
        self.assertEqual(self.post(MAX_CHART_IMAGE_BYTES="10").status_code, 413)

    def test_without_an_ai_model_it_says_so(self):
        with mock.patch("backend.llm.is_configured", return_value=False):
            r = self.post()
        self.assertEqual(r.status_code, 503)

    def test_end_to_end_the_result_is_the_kind_and_the_picture_is_not_kept(self):
        with mock.patch("backend.pipeline.classify.classify_image",
                        return_value={"kind": "chart", "stored_type": "chart", "what": "bar chart"}):
            r = self.post()
            self.assertEqual(r.status_code, 201)
            job_id = r.get_json()["job_id"]
        with self.app.app_context():
            job = db.session.get(Job, job_id)
            self.assertEqual(job.status, "done")
            self.assertEqual(json.loads(job.result), {"kind": "chart", "stored_type": "chart", "what": "bar chart"})
            self.assertEqual(job.payload, "{}")

    def test_a_model_failure_fails_the_job_with_a_message_and_still_drops_the_picture(self):
        with mock.patch("backend.pipeline.classify.classify_image",
                        side_effect=classify.ClassifyError("The AI model could not look at this picture: nope")):
            job_id = self.post().get_json()["job_id"]
        with self.app.app_context():
            job = db.session.get(Job, job_id)
            self.assertEqual(job.status, "failed")
            self.assertIn("could not look", job.error)
            self.assertEqual(job.payload, "{}")

    def test_looking_is_limited_per_person_per_hour(self):
        with mock.patch("backend.pipeline.classify.classify_image",
                        return_value={"kind": "chart", "stored_type": "chart", "what": "x"}):
            before = self.count()
            self.assertEqual(self.post(CLASSIFY_PER_HOUR=str(before)).status_code, 429)
            self.assertEqual(self.post(CLASSIFY_PER_HOUR=str(before + 1)).status_code, 201)


if __name__ == "__main__":
    unittest.main()
