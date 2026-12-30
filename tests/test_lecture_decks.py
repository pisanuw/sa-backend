"""Lecture decks: upload, find circuits, fix boxes, read, review, confirm, share, re-sync, delete.

Uses the offline mock model (CIRCUITS_MOCK=1), runs jobs inline, and renders real PDFs made with
Pillow, against a throwaway SQLite file with dev auth. No network: link fetching is tested with a
fake resolver and httpx's MockTransport.
    .venv/bin/python -m unittest tests.test_lecture_decks -v
"""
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
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/lecture_decks.sqlite"
os.environ.pop("K_SERVICE", None)
os.environ["CIRCUITS_RENDER"] = "off"

# See tests/test_circuit_jobs.py: the job runner imports the flowchart image pipeline on load.
try:
    import backend.pipeline.pipeline2  # noqa: F401
except Exception:
    _stub = types.ModuleType("backend.pipeline.pipeline2")

    def _unavailable(*args, **kwargs):
        raise RuntimeError("The flowchart image pipeline is not available in these tests")

    _stub.process_image = _unavailable
    sys.modules["backend.pipeline.pipeline2"] = _stub

import httpx  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from backend.app_factory import create_app  # noqa: E402
from backend.circuits import slides as slides_mod  # noqa: E402
from backend.circuits.slides import DeckError, check_url, download_url, fetch_link, suggest_mapping  # noqa: E402
from backend.db import db  # noqa: E402
from backend.models import Flowchart, Job, LectureDeck, StemImage  # noqa: E402


def slide(kind: int) -> Image.Image:
    """A slide with a title and a distinct drawing, so each kind hashes differently."""
    im = Image.new("RGB", (1000, 750), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((40, 20, 600, 60), fill="black")  # title bar (top tenth: ignored by the mock)
    if kind == 0:
        d.rectangle((300, 250, 700, 550), outline="black", width=8)
        d.line((100, 400, 300, 400), fill="black", width=8)
    elif kind == 1:
        d.ellipse((200, 200, 800, 650), outline="black", width=8)
    elif kind == 2:
        d.polygon([(500, 150), (900, 650), (100, 650)], outline="black", width=8)
    else:
        d.rectangle((100, 150, 900, 700), fill="black")
    return im


def pdf(*kinds) -> bytes:
    pages = [slide(k) for k in kinds]
    buf = io.BytesIO()
    pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:])
    return buf.getvalue()


class _Env:
    def __init__(self, **values):
        self.values, self.saved = values, {}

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


class DeckFlowTests(unittest.TestCase):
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

    # --- helpers -----------------------------------------------------------------------------

    def upload(self, data, title="Week 3", path="/lecture-decks"):
        return self.c.post(path, data={"file": (io.BytesIO(data), "week3.pdf", "application/pdf"), "title": title},
                           content_type="multipart/form-data")

    def make_deck(self, *kinds):
        r = self.upload(pdf(*(kinds or (0, 1))))
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        return r.get_json()

    def deck(self, deck_id):
        r = self.c.get(f"/lecture-decks/{deck_id}")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()

    def job(self, r):
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        return self.c.get(f"/jobs/{r.get_json()['job_id']}").get_json()

    def detect(self, deck_id, page=1):
        return self.job(self.c.post(f"/lecture-decks/{deck_id}/slides/{page}/detect"))

    def boxes(self, deck_id, page, boxes, confirm=True):
        return self.c.put(f"/lecture-decks/{deck_id}/slides/{page}/boxes", json={"boxes": boxes, "confirm": confirm})

    def read(self, deck_id, diagram_id):
        return self.c.post(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/process")

    def read_one(self, kinds=(0, 1)):
        """A deck with one box on slide 1, read. Returns (deck_id, diagram_id)."""
        d = self.make_deck(*kinds)
        r = self.boxes(d["deck_id"], 1, [{"box": [250, 300, 750, 800]}])
        diagram_id = r.get_json()["diagrams"][0]["diagram_id"]
        j = self.job(self.read(d["deck_id"], diagram_id))
        self.assertEqual(j["status"], "done", j)
        return d["deck_id"], diagram_id

    # --- creating ------------------------------------------------------------------------------

    def test_upload_renders_every_slide(self):
        d = self.make_deck(0, 1, 2)
        self.assertEqual(d["title"], "Week 3")
        self.assertEqual(d["stage"], "finding")
        self.assertEqual(d["counts"]["slides"], 3)
        self.assertEqual([s["page"] for s in d["slides"]], [1, 2, 3])
        self.assertEqual(d["sharing"], "private")
        img = self.c.get(d["slides"][0]["image_endpoint"])
        self.assertEqual(img.status_code, 200)
        self.assertTrue(img.get_json()["image_data_url"].startswith("data:image/png;base64,"))
        listed = self.c.get("/lecture-decks").get_json()
        self.assertIn(d["deck_id"], [x["deck_id"] for x in listed])

    def test_upload_checks(self):
        self.assertEqual(self.c.post("/lecture-decks", json={}).status_code, 400)
        r = self.upload(b"not a pdf")
        self.assertEqual(r.status_code, 400)
        self.assertIn("not a PDF", r.get_json()["error"])
        with _Env(DECK_MAX_PAGES="2"):
            r = self.upload(pdf(0, 1, 2))
        self.assertEqual(r.status_code, 400)
        self.assertIn("limit is 2", r.get_json()["error"])
        with _Env(DECK_MAX_BYTES="1000"):
            r = self.upload(pdf(0))
        self.assertEqual(r.status_code, 400)
        self.assertIn("larger than", r.get_json()["error"])

    # The limit is an address-space limit (RLIMIT_AS) set in the rendering child process. Linux enforces
    # it, which is where this runs in production and in CI; macOS does not, so a PDF is never refused
    # there and the 201 below is the answer.
    @unittest.skipIf(sys.platform == "darwin", "macOS does not enforce RLIMIT_AS")
    def test_a_pdf_that_needs_too_much_memory_is_refused(self):
        with _Env(DECK_RENDER_MEMORY_MB="60"):
            r = self.upload(pdf(0))
        self.assertEqual(r.status_code, 400)
        self.assertIn("too much memory", r.get_json()["error"])

    def test_link_errors_are_readable(self):
        r = self.c.post("/lecture-decks", json={"url": "http://127.0.0.1/slides.pdf"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("private network", r.get_json()["error"])

    def test_rename_and_stage(self):
        d = self.make_deck()
        r = self.c.patch(f"/lecture-decks/{d['deck_id']}", json={"title": "Adders", "stage": "boxes"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["title"], "Adders")
        self.assertEqual(r.get_json()["stage"], "boxes")
        self.assertEqual(self.c.patch(f"/lecture-decks/{d['deck_id']}", json={"stage": "nope"}).status_code, 400)

    def test_someone_elses_deck_is_not_found(self):
        with self.app.app_context():
            db.session.add(LectureDeck(deck_id="theirs", owner_id="someone-else", title="x"))
            db.session.commit()
        self.assertEqual(self.c.get("/lecture-decks/theirs").status_code, 404)
        self.assertEqual(self.c.delete("/lecture-decks/theirs").status_code, 404)
        self.assertNotIn("theirs", [x["deck_id"] for x in self.c.get("/lecture-decks").get_json()])

    # --- finding and boxes ------------------------------------------------------------------

    def test_find_circuits_adds_draft_boxes_once(self):
        d = self.make_deck()
        j = self.detect(d["deck_id"])
        self.assertEqual(j["status"], "done", j)
        self.assertEqual(j["result"]["found"], 1)
        deck = self.deck(d["deck_id"])
        self.assertEqual(deck["slides"][0]["status"], "found")
        found = [x for x in deck["diagrams"] if x["page"] == 1]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["origin"], "found")
        # Finding again replaces untouched found boxes instead of adding more.
        self.detect(d["deck_id"])
        self.assertEqual(len([x for x in self.deck(d["deck_id"])["diagrams"] if x["page"] == 1]), 1)

    def test_drawn_boxes_survive_finding_again(self):
        d = self.make_deck()
        self.boxes(d["deck_id"], 1, [{"box": [0, 900, 100, 1000]}], confirm=False)
        self.detect(d["deck_id"])
        origins = sorted(x["origin"] for x in self.deck(d["deck_id"])["diagrams"])
        self.assertEqual(origins, ["drawn", "found"])

    def test_a_found_box_the_person_moved_survives_finding_again(self):
        d = self.make_deck()
        self.detect(d["deck_id"])
        found = [x for x in self.deck(d["deck_id"])["diagrams"] if x["page"] == 1][0]
        # Moving it away from where the model put it makes it the person's box.
        r = self.boxes(d["deck_id"], 1, [{"diagram_id": found["diagram_id"], "box": [0, 900, 100, 1000]}],
                       confirm=False)
        self.assertEqual(r.get_json()["diagrams"][0]["box"], [0, 900, 100, 1000])
        self.detect(d["deck_id"])
        boxes = [x["box"] for x in self.deck(d["deck_id"])["diagrams"] if x["page"] == 1]
        self.assertIn([0, 900, 100, 1000], boxes)

    def test_every_kind_of_figure_is_listed_but_only_circuits_become_boxes(self):
        from backend.circuits.schemas import DetectedRegion, SlideDetection

        def region(box, kind, **kw):
            return DetectedRegion(x_min=box[0], y_min=box[1], x_max=box[2], y_max=box[3], kind="printed",
                                  what=kind, **kw)

        found = SlideDetection(regions=[
            region([100, 100, 400, 400], "a circuit", diagram_type="circuit", in_scope=True),
            region([500, 100, 900, 400], "a flowchart", diagram_type="flowchart", in_scope=False),
            region([100, 500, 400, 900], "a bar chart", diagram_type="chart", in_scope=False),
            region([500, 500, 900, 900], "a photo", diagram_type="photograph", in_scope=False,
                   context="  Figure 3. A section through the heart.  "),
        ])
        provider = mock.Mock()
        provider.detect_circuits.return_value = found
        d = self.make_deck()
        with mock.patch("backend.circuits.model.get_provider", return_value=provider):
            j = self.detect(d["deck_id"])
        self.assertEqual(j["status"], "done", j)
        self.assertEqual(j["result"]["found"], 1)
        deck = self.deck(d["deck_id"])
        self.assertEqual([x["box"] for x in deck["diagrams"] if x["page"] == 1], [[100, 100, 400, 400]])
        self.assertEqual([r["diagram_type"] for r in deck["slides"][0]["regions"]],
                         ["circuit", "flowchart", "chart", "photograph"])
        # The slide's own words about a figure are kept with it, trimmed, for describing it later.
        self.assertEqual([r["context"] for r in deck["slides"][0]["regions"]],
                         ["", "", "", "Figure 3. A section through the heart."])

    def test_the_figure_type_and_in_scope_never_disagree(self):
        from backend.circuits.schemas import DetectedRegion

        base = dict(x_min=0, y_min=0, x_max=500, y_max=500, kind="printed", what="x")
        self.assertEqual(DetectedRegion(**base, in_scope=True).diagram_type, "circuit")
        self.assertEqual(DetectedRegion(**base, in_scope=False).diagram_type, "other_diagram")
        wrong = DetectedRegion(**base, in_scope=True, diagram_type="flowchart")
        self.assertFalse(wrong.in_scope)  # the type decides
        self.assertTrue(DetectedRegion(**base, in_scope=False, diagram_type="circuit").in_scope)

    def test_without_a_model_finding_fails_and_says_to_draw(self):
        d = self.make_deck()
        with _Env(CIRCUITS_MOCK=None, ACCESSFLOW_OPENROUTER_API_KEY=None):
            j = self.detect(d["deck_id"])
        self.assertEqual(j["status"], "failed")
        self.assertIn("Draw the boxes by hand", j["error"])
        self.assertEqual(self.deck(d["deck_id"])["slides"][0]["status"], "error")

    def test_an_unexpected_error_while_finding_is_logged_not_shown(self):
        d = self.make_deck()
        broken = mock.Mock()
        broken.detect_circuits.side_effect = RuntimeError("Traceback at /srv/app/secret.py")
        with mock.patch("backend.circuits.model.get_provider", return_value=broken), \
                self.assertLogs("backend.jobs.worker", level="ERROR"):
            j = self.detect(d["deck_id"])
        self.assertEqual(j["status"], "failed")
        self.assertNotIn("/srv/app", j["error"])
        slide = self.deck(d["deck_id"])["slides"][0]
        self.assertEqual(slide["status"], "error")
        self.assertEqual(slide["detect_error"], "Finding circuits failed. Please try again, or draw the boxes by hand.")

    def test_an_unexpected_error_while_reading_a_box_is_logged_not_shown(self):
        d = self.make_deck()
        diagram_id = self.boxes(d["deck_id"], 1, [{"box": [250, 300, 750, 800]}]).get_json()["diagrams"][0]["diagram_id"]
        with mock.patch("backend.circuits.jobs.read_circuit_image", side_effect=OSError("/var/secret: denied")), \
                self.assertLogs("backend.jobs.worker", level="ERROR"):
            j = self.job(self.read(d["deck_id"], diagram_id))
        self.assertEqual(j["status"], "failed")
        self.assertNotIn("/var/secret", j["error"])
        box = next(x for x in self.deck(d["deck_id"])["diagrams"] if x["diagram_id"] == diagram_id)
        self.assertEqual(box["status"], "error")
        self.assertNotIn("/var/secret", box["error"])

    def test_model_calls_have_an_hourly_allowance(self):
        d = self.make_deck()
        with _Env(DECK_AI_CALLS_PER_HOUR="1"):
            self.assertEqual(self.c.post(f"/lecture-decks/{d['deck_id']}/slides/1/detect").status_code, 201)
            r = self.c.post(f"/lecture-decks/{d['deck_id']}/slides/2/detect")
        self.assertEqual(r.status_code, 429)

    def test_adding_and_re_pulling_decks_share_an_hourly_allowance(self):
        with _Env(DECK_CREATES_PER_HOUR="2"):
            d = self.make_deck()
            self.assertEqual(self.upload(pdf(0, 1), path=f"/lecture-decks/{d['deck_id']}/resync").status_code, 200)
            self.assertEqual(self.upload(pdf(0, 1)).status_code, 429)
            self.assertEqual(self.upload(pdf(0, 1), path=f"/lecture-decks/{d['deck_id']}/resync").status_code, 429)
        with self.app.app_context():
            kinds = sorted(json.loads(j.payload)["kind"]
                           for j in Job.query.filter_by(type="render_lecture_slides", owner_id="dev-user"))
            self.assertEqual(kinds, ["create", "resync"])
            self.assertEqual(Job.query.filter_by(type="render_lecture_slides", status="queued").count(), 0)

    def test_checking_a_linked_deck_has_an_hourly_allowance(self):
        d = self.make_deck()
        with self.app.app_context():
            deck = LectureDeck.query.filter_by(deck_id=d["deck_id"]).first()
            deck.source_kind, deck.source_url = "link", "https://example.edu/week3.pdf"
            db.session.commit()
        unreachable = mock.patch("backend.routes.lecture_decks._render_upload_or_link",
                                 side_effect=DeckError("The link took too long to download."))
        with _Env(DECK_CHECKS_PER_HOUR="1"), unreachable:
            r = self.c.get(f"/lecture-decks/{d['deck_id']}/check?force=1")
            self.assertEqual(r.get_json()["status"], "unreachable")
            self.assertEqual(self.c.get(f"/lecture-decks/{d['deck_id']}/check?force=1").status_code, 429)

    def test_an_unexpected_error_while_checking_is_logged_not_shown(self):
        d = self.make_deck()
        with self.app.app_context():
            deck = LectureDeck.query.filter_by(deck_id=d["deck_id"]).first()
            deck.source_kind, deck.source_url = "link", "https://example.edu/week3.pdf"
            db.session.commit()
        with mock.patch("backend.routes.lecture_decks._render_upload_or_link",
                        side_effect=RuntimeError("token=abc123")), \
                self.assertLogs("backend.routes.lecture_decks", level="ERROR"):
            r = self.c.get(f"/lecture-decks/{d['deck_id']}/check?force=1").get_json()
        self.assertEqual(r["status"], "unreachable")
        self.assertEqual(r["message"], "The slides could not be checked just now.")

    def test_boxes_are_replaced_moved_and_removed(self):
        d = self.make_deck()
        r = self.boxes(d["deck_id"], 1, [{"box": [100, 100, 400, 400]}, {"box": [500, 500, 900, 900]}])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "confirmed")
        a, b = r.get_json()["diagrams"]
        r = self.boxes(d["deck_id"], 1, [{"diagram_id": a["diagram_id"], "box": [100, 100, 450, 450]}])
        ds = r.get_json()["diagrams"]
        self.assertEqual(len(ds), 1)
        self.assertEqual(ds[0]["box"], [100, 100, 450, 450])

    def test_box_checks(self):
        d = self.make_deck()
        self.assertEqual(self.boxes(d["deck_id"], 1, [{"box": [1, 2, 3]}]).status_code, 400)
        self.assertEqual(self.boxes(d["deck_id"], 1, [{"box": [100, 100, 101, 101]}]).status_code, 400)
        self.assertEqual(self.boxes(d["deck_id"], 1, [{"box": [0, 0, 500, 500]}] * 21).status_code, 400)
        self.assertEqual(self.boxes(d["deck_id"], 9, []).status_code, 404)
        # Out-of-range numbers are clamped and ordered.
        r = self.boxes(d["deck_id"], 1, [{"box": [1200, 900, -5, 100]}])
        self.assertEqual(r.get_json()["diagrams"][0]["box"], [0, 100, 1000, 900])

    # --- reading, the attempts cap, review ----------------------------------------------------

    def test_read_a_box(self):
        deck_id, diagram_id = self.read_one()
        g = self.c.get(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}").get_json()
        self.assertEqual(g["status"], "done")
        self.assertEqual(g["title"], "Half adder")
        self.assertEqual(g["result"]["json_data"]["circuit"]["netlist"]["inputs"], ["A", "B"])
        self.assertTrue(g["has_crop"])
        crop = self.c.get(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/image")
        self.assertEqual(crop.status_code, 200)

    def test_each_box_is_read_at_most_twice(self):
        deck_id, diagram_id = self.read_one()
        self.assertEqual(self.job(self.read(deck_id, diagram_id))["status"], "done")
        r = self.read(deck_id, diagram_id)
        self.assertEqual(r.status_code, 409)
        self.assertIn("read twice", r.get_json()["error"])
        # Moving the box starts again.
        self.boxes(deck_id, 1, [{"diagram_id": diagram_id, "box": [200, 300, 750, 800]}])
        self.assertEqual(self.read(deck_id, diagram_id).status_code, 201)

    def test_a_failed_read_can_be_entered_by_hand(self):
        d = self.make_deck()
        diagram_id = self.boxes(d["deck_id"], 1, [{"box": [250, 300, 750, 800]}]).get_json()["diagrams"][0]["diagram_id"]
        with _Env(CIRCUITS_MOCK=None, ACCESSFLOW_OPENROUTER_API_KEY=None):
            j = self.job(self.read(d["deck_id"], diagram_id))
        self.assertEqual(j["status"], "failed")
        g = self.c.get(f"/lecture-decks/{d['deck_id']}/diagrams/{diagram_id}").get_json()
        self.assertEqual(g["status"], "error")
        self.assertIn("No AI model", g["error"])

        from tests import circuit_fixtures as fx

        r = self.c.patch(f"/lecture-decks/{d['deck_id']}/diagrams/{diagram_id}", json={
            "json_data": {"circuit": {"netlist": fx.full_adder().model_dump(mode="json")}},
            "title": "Full adder", "short_alt": "A full adder.", "summary": "## Purpose\nAdds three bits.",
            "reviewed": True,
        })
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        g = r.get_json()
        self.assertEqual(g["status"], "done")
        self.assertTrue(g["reviewed"])
        self.assertTrue(g["result"]["json_data"]["circuit"]["tactile"]["schematic_svg"])

    def test_review_edits_are_checked(self):
        deck_id, diagram_id = self.read_one()
        bad = {"circuit": {"netlist": {"inputs": ["A"], "gates": [], "outputs": [{"name": "Y", "source": "Q"}]}}}
        r = self.c.patch(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}", json={"json_data": bad})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.get_json()["problems"])
        r = self.c.patch(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}", json={"short_alt": "x" * 2000})
        self.assertEqual(r.status_code, 400)

    # --- confirming ---------------------------------------------------------------------------

    def test_confirm_lists_what_is_missing_and_saves_nothing(self):
        d = self.make_deck()
        diagram_id = self.boxes(d["deck_id"], 1, [{"box": [250, 300, 750, 800]}]).get_json()["diagrams"][0]["diagram_id"]
        r = self.c.post(f"/lecture-decks/{d['deck_id']}/diagrams/{diagram_id}/confirm")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["missing"], ["circuit", "short_alt", "summary"])
        with self.app.app_context():
            self.assertEqual(Flowchart.query.filter_by(title="Week 3 - slide 1").count(), 0)

    def test_confirm_with_an_empty_description_is_refused(self):
        deck_id, diagram_id = self.read_one()
        self.c.patch(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}", json={"summary": "  "})
        r = self.c.post(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/confirm")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["missing"], ["summary"])

    def test_confirm_makes_its_own_stem_image_with_its_own_image(self):
        deck_id, diagram_id = self.read_one()
        r = self.c.post(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/confirm")
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        fid = r.get_json()["flowchart_id"]
        row = self.c.get(f"/get/{fid}").get_json()
        self.assertEqual(row["flowchart_type"], "circuit")
        self.assertEqual(row["title"], "Half adder")
        self.assertEqual(row["sharing"], "private")  # the deck is private
        # Removing the STEM image's picture leaves the deck's crop alone.
        self.assertEqual(self.c.delete(f"/flowcharts/{fid}/image").status_code, 200)
        self.assertEqual(self.c.get(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/image").status_code, 200)
        # Confirming again updates the same STEM image.
        self.c.patch(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}", json={"title": "HA"})
        r = self.c.post(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/confirm")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["flowchart_id"], fid)
        self.assertEqual(self.c.get(f"/get/{fid}").get_json()["title"], "HA")

    # --- sharing and the student page --------------------------------------------------------

    def test_sharing_the_deck_shares_its_confirmed_diagrams(self):
        deck_id, diagram_id = self.read_one()
        fid = self.c.post(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/confirm").get_json()["flowchart_id"]
        r = self.c.put(f"/lecture-decks/{deck_id}/sharing", json={"sharing": "link"})
        self.assertEqual(r.status_code, 200)
        slug = r.get_json()["public_slug"]
        page = self.c.get(f"/d/{slug}")
        self.assertEqual(page.status_code, 200)
        items = page.get_json()["diagrams"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Half adder")
        self.assertIsNone(items[0]["image_endpoint"])  # crops are not shown by default
        self.assertEqual(self.c.get(f"/p/{items[0]['public_slug']}").status_code, 200)
        self.assertEqual(self.c.get(f"/p/{items[0]['public_slug']}/image").status_code, 404)
        self.assertEqual(self.c.get(f"/get/{fid}").get_json()["sharing"], "link")

        self.c.put(f"/lecture-decks/{deck_id}/sharing", json={"image_public": True})
        items = self.c.get(f"/d/{slug}").get_json()["diagrams"]
        self.assertEqual(self.c.get(items[0]["image_endpoint"]).status_code, 200)

        self.c.put(f"/lecture-decks/{deck_id}/sharing", json={"sharing": "private"})
        self.assertEqual(self.c.get(f"/d/{slug}").status_code, 404)
        self.assertEqual(self.c.get(f"/get/{fid}").get_json()["sharing"], "private")
        self.assertEqual(self.c.put(f"/lecture-decks/{deck_id}/sharing", json={"sharing": "x"}).status_code, 400)

    def test_unconfirmed_diagrams_are_not_on_the_student_page(self):
        deck_id, _ = self.read_one()
        slug = self.c.put(f"/lecture-decks/{deck_id}/sharing", json={"sharing": "link"}).get_json()["public_slug"]
        self.assertEqual(self.c.get(f"/d/{slug}").get_json()["diagrams"], [])

    # --- deleting --------------------------------------------------------------------------------

    def test_delete_purges_images_and_keeps_confirmed_diagrams_private(self):
        deck_id, diagram_id = self.read_one()
        fid = self.c.post(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/confirm").get_json()["flowchart_id"]
        slug = self.c.put(f"/lecture-decks/{deck_id}/sharing", json={"sharing": "public"}).get_json()["public_slug"]
        with self.app.app_context():
            before = StemImage.query.count()
        r = self.c.delete(f"/lecture-decks/{deck_id}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["diagrams_kept_private"], 1)
        with self.app.app_context():
            self.assertEqual(StemImage.query.count(), before - 3)  # two slides and one crop
        self.assertEqual(self.c.get(f"/lecture-decks/{deck_id}").status_code, 404)
        self.assertEqual(self.c.get(f"/d/{slug}").status_code, 404)
        row = self.c.get(f"/get/{fid}").get_json()
        self.assertEqual(row["sharing"], "private")
        # Its own copy of the crop is unaffected by purging the deck's images.
        self.assertEqual(self.c.get(f"/get/{fid}/image").status_code, 200)

    # --- the slides changed -------------------------------------------------------------------

    def test_check_is_only_for_linked_decks(self):
        d = self.make_deck()
        self.assertEqual(self.c.get(f"/lecture-decks/{d['deck_id']}/check").get_json()["status"], "not_linked")

    def test_resync_keeps_work_on_slides_that_did_not_change(self):
        deck_id, diagram_id = self.read_one(kinds=(0, 1))
        self.c.post(f"/lecture-decks/{deck_id}/diagrams/{diagram_id}/confirm")
        # The new version adds a slide at the front: old slide 1 is now slide 2.
        r = self.upload(pdf(2, 0, 1), path=f"/lecture-decks/{deck_id}/resync")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        s = r.get_json()["suggestions"]
        self.assertEqual(s, [{"old": 1, "new": 2, "changed": False, "match": "exact"}])
        r = self.c.post(f"/lecture-decks/{deck_id}/resync/apply", json={"mapping": s, "find_on": [1]})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        d = r.get_json()
        self.assertEqual(d["counts"]["slides"], 3)
        self.assertEqual(d["find_on"], [1])
        moved = d["diagrams"][0]
        self.assertEqual((moved["page"], moved["status"]), (2, "confirmed"))
        self.assertEqual([x["status"] for x in d["slides"]], ["new", "confirmed", "new"])
        self.assertEqual(self.c.post(f"/lecture-decks/{deck_id}/resync/apply", json={}).status_code, 409)

    def test_resync_marks_changed_slides_for_review(self):
        deck_id, diagram_id = self.read_one(kinds=(0, 1))
        self.upload(pdf(3, 1), path=f"/lecture-decks/{deck_id}/resync")
        r = self.c.post(f"/lecture-decks/{deck_id}/resync/apply",
                        json={"mapping": [{"old": 1, "new": 1, "changed": True}]})
        d = r.get_json()
        self.assertEqual(d["diagrams"][0]["status"], "draft")
        self.assertFalse(d["diagrams"][0]["has_result"])
        self.assertEqual(d["slides"][0]["status"], "found")

    def test_resync_can_be_cancelled_and_checks_the_mapping(self):
        deck_id, _ = self.read_one(kinds=(0, 1))
        self.upload(pdf(0, 1), path=f"/lecture-decks/{deck_id}/resync")
        r = self.c.post(f"/lecture-decks/{deck_id}/resync/apply", json={"mapping": [{"old": 1, "new": 7}]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], "Slide 7 is not in the new version of the deck.")
        r = self.c.post(f"/lecture-decks/{deck_id}/resync/apply", json={"mapping": [{"old": "one", "new": 1}]})
        self.assertEqual(r.status_code, 400)
        self.assertNotIn("invalid literal", r.get_json()["error"])  # no Python error text
        self.assertEqual(self.c.delete(f"/lecture-decks/{deck_id}/resync").status_code, 200)
        self.assertFalse(self.deck(deck_id)["has_pending_resync"])


class MappingTests(unittest.TestCase):
    def test_exact_then_similar_then_same_page(self):
        old = [{"page": 1, "hash": "a", "dhash": "0" * 16}, {"page": 2, "hash": "b", "dhash": "f" * 16},
               {"page": 3, "hash": "c", "dhash": "00000000ffffffff"}]
        new = [{"page": 1, "hash": "x", "dhash": "0000000000000003"},  # slide 1, slightly edited
               {"page": 2, "hash": "z", "dhash": "ffffffff00000000"},
               {"page": 3, "hash": "b", "dhash": "f" * 16}]  # old slide 2, moved
        got = {m["old"]: m for m in suggest_mapping(old, new, [1, 2, 3])}
        self.assertEqual((got[1]["new"], got[1]["match"], got[1]["changed"]), (1, "similar", True))
        self.assertEqual((got[2]["new"], got[2]["match"], got[2]["changed"]), (3, "exact", False))
        # Old slide 3 matches nothing and its page number is taken by old slide 2: nowhere to go.
        self.assertEqual((got[3]["new"], got[3]["match"]), (None, "none"))

    def test_a_slide_that_is_gone_maps_to_nothing(self):
        old = [{"page": 5, "hash": "a", "dhash": "0" * 16}]
        new = [{"page": 1, "hash": "b", "dhash": "f" * 16}]
        self.assertEqual(suggest_mapping(old, new, [5])[0]["new"], None)


class LinkTests(unittest.TestCase):
    PUBLIC = "93.184.216.34"

    def resolver(self, table):
        def resolve(host, port):
            if host not in table:
                raise DeckError(f"Could not find the server {host}.")
            return table[host]
        return resolve

    def test_share_links_become_pdf_downloads(self):
        self.assertEqual(download_url("https://docs.google.com/presentation/d/AbC_1-x/edit#slide=id.p"),
                         "https://docs.google.com/presentation/d/AbC_1-x/export/pdf")
        self.assertEqual(download_url("https://drive.google.com/file/d/XyZ/view?usp=sharing"),
                         "https://drive.google.com/uc?export=download&id=XyZ")
        self.assertEqual(download_url("https://www.dropbox.com/s/k/w.pdf?dl=0"), "https://www.dropbox.com/s/k/w.pdf?dl=1")
        self.assertEqual(download_url("https://www.dropbox.com/s/k/w.pdf"), "https://www.dropbox.com/s/k/w.pdf?dl=1")
        self.assertEqual(download_url("https://example.edu/w.pdf"), "https://example.edu/w.pdf")

    def test_private_and_odd_addresses_are_refused(self):
        bad = {
            "loop.test": ["127.0.0.1"], "lan.test": ["10.1.2.3"], "meta.test": ["169.254.169.254"],
            "v6.test": ["::1"], "mapped.test": ["::ffff:10.0.0.1"], "cgnat.test": ["100.64.0.1"],
            "mixed.test": [self.PUBLIC, "192.168.0.1"],
        }
        resolve = self.resolver(bad)
        for host in bad:
            with self.subTest(host=host), self.assertRaises(DeckError):
                check_url(f"https://{host}/x.pdf", resolve)
        ok = self.resolver({"example.edu": [self.PUBLIC]})
        for url in ("ftp://example.edu/x.pdf", "https://example.edu:8443/x.pdf", "https://u:p@example.edu/x.pdf",
                    "file:///etc/passwd", "https:///nohost"):
            with self.subTest(url=url), self.assertRaises(DeckError):
                check_url(url, ok)
        self.assertEqual(check_url("https://example.edu/x.pdf", ok)[3], self.PUBLIC)

    def test_fetch_connects_to_the_checked_address(self):
        seen = []

        def handler(request: httpx.Request):
            seen.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
            return httpx.Response(200, content=b"%PDF-1.4 fake", headers={"content-type": "application/pdf"})

        got = fetch_link("https://example.edu/w.pdf", 10_000, 5, resolve=self.resolver({"example.edu": [self.PUBLIC]}),
                         transport=httpx.MockTransport(handler))
        self.assertEqual(got.data, b"%PDF-1.4 fake")
        self.assertEqual(got.filename, "w.pdf")
        self.assertEqual(seen, [(self.PUBLIC, "example.edu", "example.edu")])

    def test_every_redirect_is_checked(self):
        def handler(request):
            return httpx.Response(302, headers={"location": "http://internal.test/admin"})

        resolve = self.resolver({"example.edu": [self.PUBLIC], "internal.test": ["10.0.0.5"]})
        with self.assertRaises(DeckError) as e:
            fetch_link("https://example.edu/w.pdf", 10_000, 5, resolve=resolve, transport=httpx.MockTransport(handler))
        self.assertIn("private network", str(e.exception))

    def test_too_many_redirects(self):
        def handler(request):
            return httpx.Response(302, headers={"location": "https://example.edu/again"})

        with self.assertRaises(DeckError) as e:
            fetch_link("https://example.edu/w.pdf", 10_000, 5, resolve=self.resolver({"example.edu": [self.PUBLIC]}),
                       transport=httpx.MockTransport(handler))
        self.assertIn("too many times", str(e.exception))

    def test_size_sign_in_and_web_page_answers(self):
        resolve = self.resolver({"example.edu": [self.PUBLIC]})
        cases = [
            (httpx.Response(200, content=b"%PDF-" + b"x" * 5000), "larger than"),
            (httpx.Response(403), "needs a sign-in"),
            (httpx.Response(500), "error (500)"),
            (httpx.Response(200, content=b"<!doctype html><html><body>Sign in</body></html>"), "web page"),
            (httpx.Response(200, content=b"PK\x03\x04"), "did not return a PDF"),
        ]
        for response, message in cases:
            with self.subTest(message=message), self.assertRaises(DeckError) as e:
                fetch_link("https://example.edu/w.pdf", 1000, 5, resolve=resolve,
                           transport=httpx.MockTransport(lambda request, r=response: r))
            self.assertIn(message, str(e.exception))

    def test_network_errors_are_named_in_plain_words(self):
        resolve = self.resolver({"example.edu": [self.PUBLIC]})
        cases = [
            (httpx.ConnectTimeout("timed out connecting to 93.184.216.34:443"), "took too long"),
            (httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] internal detail"), "Could not connect"),
            (httpx.RemoteProtocolError("peer closed connection"), "Could not download"),
        ]
        for error, message in cases:
            def handler(request, error=error):
                raise error

            with self.subTest(message=message), self.assertRaises(DeckError) as e:
                fetch_link("https://example.edu/w.pdf", 1000, 5, resolve=resolve, transport=httpx.MockTransport(handler))
            self.assertIn(message, str(e.exception))
            self.assertNotIn(type(error).__name__, str(e.exception))
            self.assertNotIn("internal detail", str(e.exception))

    def test_the_real_resolver_refuses_localhost(self):
        with self.assertRaises(DeckError):
            check_url("http://localhost/x.pdf", slides_mod._resolve)


if __name__ == "__main__":
    unittest.main()
