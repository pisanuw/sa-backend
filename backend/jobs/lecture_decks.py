"""The work behind lecture decks: rendering slides, finding circuits on a slide, reading one box.

Rendering runs inside the request that uploads or re-pulls the slides (one sandboxed subprocess,
see backend/circuits/pdf_render.py). Finding and reading call the AI model, so each runs as its own
small job (one slide or one box): on Cloud Run's inline mode every job fits in one request, and an
always-on worker just picks them up. Nothing here commits half-done work: a failure leaves the
slide or diagram marked "error" with a message, never stuck in "finding" or "processing".
"""
import io
import json
import os

from PIL import Image

from backend.circuits.slides import DeckError, clean_box, crop_box, deck_hash, iou
from backend.db import db
from backend.image_store import get_store
from backend.models import LectureDeck, LectureDiagram, LectureSlide

DETECT_ASK = "Find every diagram on this slide and say which ones are logic gate circuits."
MAX_ATTEMPTS = 2  # model reads per box; moving the box starts again
SAME_BOX_IOU = 0.5


class DeckJobError(Exception):
    """A deck job could not finish; the message is safe to show to the person."""


def _int_env(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


# --- slides ----------------------------------------------------------------------------------


def store_rendered(owner_id, rendered) -> list[dict]:
    """Put rendered slides in the image store. Returns [{page, image_id, width, height, hash, dhash}]."""
    store = get_store()
    return [
        {"page": s.page, "image_id": store.put(owner_id, s.png, "image/png"), "width": s.width,
         "height": s.height, "hash": s.hash, "dhash": s.dhash}
        for s in rendered
    ]


def add_slides(deck: LectureDeck, stored: list[dict], status="new") -> None:
    for s in stored:
        db.session.add(LectureSlide(
            deck_id=deck.deck_id, page=s["page"], image_id=s["image_id"], width=s["width"], height=s["height"],
            content_hash=s["hash"], dhash=s["dhash"], status=status,
        ))
    deck.source_hash = deck_hash([s["hash"] for s in stored])


def slide_image(slide: LectureSlide) -> Image.Image:
    got = get_store().get(slide.image_id)
    if not got:
        raise DeckJobError("The slide image is missing. Upload the slides again.")
    return Image.open(io.BytesIO(got[0])).convert("RGB")


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# --- finding circuits on one slide -------------------------------------------------------------


def detect_slide(deck: LectureDeck, slide: LectureSlide) -> dict:
    """Ask the model where the diagrams are, and add a draft box for each circuit it finds.

    Boxes the TA drew, moved or reviewed are kept; earlier untouched found boxes are replaced; a
    found box that overlaps a kept one is not added again. Raises DeckJobError.
    """
    from backend.circuits.model import ProviderError, get_provider
    from backend.circuits.pipeline import MAX_IMAGE_SIDE
    from backend.circuits.prompts import load_prompt

    try:
        img = slide_image(slide)
        img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
        found = get_provider().detect_circuits(_png(img), "image/png", load_prompt("detect"), DETECT_ASK)
    except (ProviderError, DeckJobError) as e:
        slide.status = "error"
        slide.detect_error = str(e) if "by hand" in str(e) else f"{e} Draw the boxes by hand."
        db.session.commit()
        raise DeckJobError(slide.detect_error) from e

    regions = []
    for r in found.regions:
        try:
            box = clean_box([r.x_min, r.y_min, r.x_max, r.y_max])
        except ValueError:
            continue
        regions.append({"box": box, "in_scope": r.in_scope, "diagram_type": r.diagram_type, "kind": r.kind,
                        "what": r.what[:200], "context": (r.context or "").strip()[:300]})

    existing = LectureDiagram.query.filter_by(deck_id=deck.deck_id, page=slide.page).all()
    kept = []
    for d in existing:
        if d.origin == "found" and d.status == "draft" and not d.reviewed:
            db.session.delete(d)
        else:
            kept.append(json.loads(d.box_json))
    added = 0
    for r in regions:
        if r["in_scope"] and all(iou(r["box"], k) < SAME_BOX_IOU for k in kept):
            db.session.add(new_diagram(deck, slide.page, r["box"], "found"))
            kept.append(r["box"])
            added += 1
    slide.status = "found"
    slide.detect_error = None
    slide.detect_json = json.dumps(regions)
    db.session.commit()
    return {"deck_id": deck.deck_id, "page": slide.page, "found": added, "regions": regions}


def new_diagram(deck: LectureDeck, page: int, box, origin: str) -> LectureDiagram:
    import uuid

    return LectureDiagram(diagram_id=str(uuid.uuid4()), deck_id=deck.deck_id, page=page,
                          box_json=json.dumps(clean_box(box)), origin=origin, status="draft", kind="circuit")


# --- reading one box -----------------------------------------------------------------------------


def process_diagram(deck: LectureDeck, diagram: LectureDiagram) -> dict:
    """Crop the box from its slide and read the circuit in it. Raises DeckJobError.

    The crop is kept (owned by the deck) so the TA can compare. If the box was moved or deleted
    while the model was working, the result is dropped.
    """
    from backend.circuits.jobs import CircuitJobError, read_circuit_image

    box_then = diagram.box_json
    slide = LectureSlide.query.filter_by(deck_id=deck.deck_id, page=diagram.page).first()
    try:
        if slide is None:
            raise DeckJobError("The slide for this box is gone.")
        crop = _png(crop_box(slide_image(slide), json.loads(diagram.box_json)))
        store = get_store()
        old_crop = diagram.crop_image_id
        diagram.crop_image_id = store.put(deck.owner_id, crop, "image/png")
        if old_crop:
            store.delete(old_crop)
        db.session.commit()
        result = read_circuit_image(crop)
    except (CircuitJobError, DeckJobError) as e:
        db.session.rollback()
        latest = db.session.get(LectureDiagram, diagram.id)
        if latest is not None and latest.status == "processing":
            latest.status = "error"
            latest.error = str(e)
            db.session.commit()
        raise DeckJobError(str(e)) from e

    latest = db.session.get(LectureDiagram, diagram.id)
    if latest is None or latest.status != "processing" or latest.box_json != box_then:
        return {"diagram_id": diagram.diagram_id, "dropped": True}
    latest.result_json = json.dumps(result)
    latest.status = "done"
    latest.error = None
    latest.reviewed = False
    latest.slide_hash = slide.content_hash
    db.session.commit()
    return {"diagram_id": latest.diagram_id, "title": result["title"]}


def mark_failed(diagram_id: str, message: str) -> None:
    """Used by the job runner when something unexpected stops a diagram job."""
    d = LectureDiagram.query.filter_by(diagram_id=diagram_id).first()
    if d is not None and d.status == "processing":
        d.status = "error"
        d.error = message
        db.session.commit()


def mark_slide_failed(deck_id: str, page: int, message: str) -> None:
    s = LectureSlide.query.filter_by(deck_id=deck_id, page=page).first()
    if s is not None and s.status == "finding":
        s.status = "error"
        s.detect_error = message
        db.session.commit()


# --- deleting images --------------------------------------------------------------------------


def purge_deck_images(deck: LectureDeck) -> int:
    """Remove every slide, crop and pending-slide image the deck owns. Does not commit."""
    store = get_store()
    n = 0
    for s in LectureSlide.query.filter_by(deck_id=deck.deck_id).all():
        n += store.delete(s.image_id)
    for d in LectureDiagram.query.filter_by(deck_id=deck.deck_id).all():
        n += store.delete(d.crop_image_id)
    n += discard_pending(deck)
    return n


def discard_pending(deck: LectureDeck) -> int:
    """Drop a re-pulled version that was never applied. Does not commit."""
    if not deck.pending_json:
        return 0
    store = get_store()
    n = 0
    for s in json.loads(deck.pending_json).get("slides", []):
        n += store.delete(s.get("image_id"))
    deck.pending_json = None
    return n


__all__ = [
    "DeckError", "DeckJobError", "MAX_ATTEMPTS", "add_slides", "detect_slide", "discard_pending",
    "mark_failed", "mark_slide_failed", "new_diagram", "process_diagram", "purge_deck_images",
    "store_rendered",
]
