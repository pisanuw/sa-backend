"""Lecture decks: a TA uploads slides, checks the circuits found on them, and shares one page.

Flow: upload a PDF or a link (slides are rendered at once) -> find circuits on each slide (one job
per slide) -> the TA fixes the boxes -> each box is read (one job per box, at most two tries) ->
the TA reviews and confirms each diagram, which becomes its own STEM image -> the deck is shared
at /d/<slug>, listing each diagram with a link to its /p/ page.

Every /lecture-decks route is for the deck's owner only. Kept apart from the slide decks proposed
in backend PR #5 (/decks); see docs/lecture-decks.md.
"""
import json
import logging
import os
import uuid
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request

from backend.auth import require_auth
from backend.circuits.slides import DeckError, clean_box, suggest_mapping
from backend.db import db
from backend.image_store import get_store, to_data_url
from backend.jobs import lecture_decks as work
from backend.jobs import quota
from backend.models import Flowchart, LectureDeck, LectureDiagram, LectureSlide
from backend.routes.api import (
    CIRCUIT_TYPE,
    SHARING_STATES,
    _CircuitRejected,
    apply_sharing,
    circuit_error,
    circuit_json_for_save,
    current_sharing,
)
from backend.routes.jobs import JOB_TIMEOUT_SECONDS, run_inline_if_enabled

lecture_decks_bp = Blueprint("lecture_decks", __name__)
log = logging.getLogger(__name__)

MAX_BOXES_PER_SLIDE = 20
MAX_TITLE = 200
MAX_ALT = 1000
MAX_SUMMARY = 20000
STAGES = ("finding", "boxes", "review", "overview")

# Hourly allowances per person, counted from the jobs table (backend/jobs/quota.py). Model calls
# are jobs already; rendering and checking slides run inside the request and add a row of their own.
DECK_AI_JOB_TYPES = ("detect_lecture_slide", "process_lecture_diagram")
RENDER_JOB_TYPE = "render_lecture_slides"  # a new deck, or a new version pulled for one
CHECK_JOB_TYPE = "check_lecture_slides"    # a linked deck checked for changes


def _int_env(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def circuit_ai_allowed():
    """A deck makes many model calls (one per slide, one per box), so decks get their own hourly
    allowance per person (DECK_AI_CALLS_PER_HOUR, 120) apart from single-circuit reads."""
    return quota.within(g.user_id, DECK_AI_JOB_TYPES, _int_env("DECK_AI_CALLS_PER_HOUR", 120))


def _render_allowed(kind, deck_id=None):
    """Creating a deck and pulling a new version both render every slide: DECK_CREATES_PER_HOUR (20)
    covers the two together. Records the attempt when allowed."""
    if not quota.within(g.user_id, (RENDER_JOB_TYPE,), _int_env("DECK_CREATES_PER_HOUR", 20)):
        return False
    quota.record(g.user_id, RENDER_JOB_TYPE, {"kind": kind, "deck_id": deck_id})
    return True


def _error(status, msg, **extra):
    return jsonify({"error": msg, **extra}), status


def _iso(dt):
    return dt.isoformat() if dt else None


# --- lookups -----------------------------------------------------------------------------------


def _deck_or_none(deck_id):
    return (LectureDeck.query.filter_by(deck_id=deck_id, owner_id=g.user_id)
            .filter(LectureDeck.deleted_at.is_(None)).first())


def _slide_or_none(deck, page):
    return LectureSlide.query.filter_by(deck_id=deck.deck_id, page=page).first()


def _diagram_or_none(deck, diagram_id):
    return LectureDiagram.query.filter_by(deck_id=deck.deck_id, diagram_id=diagram_id).first()


def _owned_flowchart(flowchart_id):
    if not flowchart_id:
        return None
    return (Flowchart.query.filter_by(flowchart_id=flowchart_id, owner_id=g.user_id)
            .filter(Flowchart.deleted_at.is_(None)).first())


# --- serialization ---------------------------------------------------------------------------


def _result(d):
    try:
        return json.loads(d.result_json) if d.result_json else None
    except ValueError:
        return None


def serialize_diagram(d, slide_hash=None, full=False):
    result = _result(d)
    out = {
        "diagram_id": d.diagram_id,
        "page": d.page,
        "kind": d.kind,
        "box": json.loads(d.box_json),
        "origin": d.origin,
        "status": d.status,
        "reviewed": bool(d.reviewed),
        "attempts": d.attempts,
        "attempts_left": max(0, work.MAX_ATTEMPTS - d.attempts),
        "error": d.error,
        "flowchart_id": d.flowchart_id,
        "has_crop": bool(d.crop_image_id),
        # The slide changed after this box was read (after a re-sync).
        "stale": bool(d.slide_hash and slide_hash and d.slide_hash != slide_hash),
        "title": (result or {}).get("title"),
        "short_alt": (result or {}).get("short_alt"),
        "has_result": result is not None,
    }
    if full:
        out["result"] = result
    return out


def serialize_deck(deck, detail=False):
    slides = LectureSlide.query.filter_by(deck_id=deck.deck_id).order_by(LectureSlide.page).all()
    diagrams = (LectureDiagram.query.filter_by(deck_id=deck.deck_id)
                .order_by(LectureDiagram.page, LectureDiagram.id).all())
    out = {
        "deck_id": deck.deck_id,
        "title": deck.title,
        "source_kind": deck.source_kind,
        "source_url": deck.source_url,
        "source_name": deck.source_name,
        "stage": deck.stage,
        "error": deck.error,
        "sharing": current_sharing(deck),
        "public_slug": deck.public_slug if deck.is_published else None,
        "image_public": bool(deck.image_public),
        "has_pending_resync": bool(deck.pending_json),
        "created_at": _iso(deck.created_at),
        "updated_at": _iso(deck.updated_at),
        "counts": {
            "slides": len(slides),
            "diagrams": len(diagrams),
            "read": sum(1 for d in diagrams if d.result_json),
            "confirmed": sum(1 for d in diagrams if d.status == "confirmed"),
        },
    }
    if detail:
        hashes = {s.page: s.content_hash for s in slides}
        out["slides"] = [{
            "page": s.page,
            "width": s.width,
            "height": s.height,
            "status": s.status,
            "detect_error": s.detect_error,
            "regions": json.loads(s.detect_json) if s.detect_json else None,
            "image_endpoint": f"/lecture-decks/{deck.deck_id}/slides/{s.page}/image",
        } for s in slides]
        out["diagrams"] = [serialize_diagram(d, hashes.get(d.page)) for d in diagrams]
        out["check"] = json.loads(deck.check_json) if deck.check_json else None
    return out


# --- creating and listing ----------------------------------------------------------------------


def _render_upload_or_link(data_bytes=None, url=None):
    """Rendered slides from PDF bytes or a link. Returns (slides, source_name). Raises DeckError."""
    from backend.circuits.pdf_render import limits, render_pdf
    from backend.circuits.slides import fetch_link

    if data_bytes is None:
        fetched = fetch_link(url, limits()["max_bytes"], float(_int_env("DECK_LINK_TIMEOUT_S", 20)))
        return render_pdf(fetched.data), fetched.filename
    return render_pdf(data_bytes), None


def _read_pdf_upload():
    """(bytes, filename) from the multipart field `file`, or (None, None). Raises DeckError."""
    from backend.circuits.pdf_render import limits

    file = request.files.get("file")
    if not file or not file.filename:
        return None, None
    limit = limits()["max_bytes"]
    data = file.read(limit + 1)
    if not data:
        raise DeckError("The file is empty.")
    if len(data) > limit:
        raise DeckError(f"The PDF is larger than {limit // (1024 * 1024)} MB.")
    return data, file.filename


@lecture_decks_bp.route("/lecture-decks", methods=["POST"])
@require_auth
def create_deck():
    """Create a deck from a PDF (multipart `file`, optional `title`) or a link (JSON {url, title?}).
    The slides are rendered before this answers; finding circuits is started per slide after."""
    if not _render_allowed("create"):
        return _error(429, "You have added a lot of decks in the last hour. Please wait a while and try again.")
    body = request.get_json(silent=True) or {}
    try:
        data, filename = _read_pdf_upload()
        url = None
        if data is None:
            url = (body.get("url") or "").strip()
            if not url:
                return _error(400, "Upload a PDF of the slides, or give a link to them")
            if len(url) > 2000:
                return _error(400, "That link is too long")
        rendered, fetched_name = _render_upload_or_link(data, url)
    except DeckError as e:
        return _error(400, str(e))

    title = (request.form.get("title") or body.get("title") or "").strip()
    name = filename or fetched_name or url or "Slides"
    deck = LectureDeck(
        deck_id=str(uuid.uuid4()), owner_id=g.user_id,
        title=(title or os.path.splitext(os.path.basename(name))[0] or "Lecture slides")[:255],
        source_kind="link" if url else "upload", source_url=url,
        source_name=(name or "")[:255], stage="finding",
    )
    try:
        db.session.add(deck)
        work.add_slides(deck, work.store_rendered(g.user_id, rendered))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return jsonify(serialize_deck(deck, detail=True)), 201


@lecture_decks_bp.route("/lecture-decks", methods=["GET"])
@require_auth
def list_decks():
    decks = (LectureDeck.query.filter_by(owner_id=g.user_id).filter(LectureDeck.deleted_at.is_(None))
             .order_by(LectureDeck.created_at.desc()).all())
    return jsonify([serialize_deck(d) for d in decks]), 200


@lecture_decks_bp.route("/lecture-decks/<deck_id>", methods=["GET"])
@require_auth
def get_deck(deck_id):
    deck = _deck_or_none(deck_id)
    if not deck:
        return _error(404, "Deck not found")
    return jsonify(serialize_deck(deck, detail=True)), 200


@lecture_decks_bp.route("/lecture-decks/<deck_id>", methods=["PATCH"])
@require_auth
def update_deck(deck_id):
    """Rename the deck or remember where the TA is ({title?, stage?})."""
    deck = _deck_or_none(deck_id)
    if not deck:
        return _error(404, "Deck not found")
    data = request.get_json(silent=True) or {}
    if "title" in data:
        title = data["title"]
        if not isinstance(title, str) or not title.strip() or len(title) > 255:
            return _error(400, "The title must be 1 to 255 characters")
        deck.title = title.strip()
    if "stage" in data:
        if data["stage"] not in STAGES:
            return _error(400, "stage must be one of " + ", ".join(STAGES))
        deck.stage = data["stage"]
    db.session.commit()
    return jsonify(serialize_deck(deck)), 200


@lecture_decks_bp.route("/lecture-decks/<deck_id>", methods=["DELETE"])
@require_auth
def delete_deck(deck_id):
    """Delete the deck, its slide and crop images. Confirmed diagrams stay in the owner's STEM
    images, made private, since the deck page that shared them is gone."""
    deck = _deck_or_none(deck_id)
    if not deck:
        return _error(404, "Deck not found")
    diagrams = LectureDiagram.query.filter_by(deck_id=deck.deck_id).all()
    kept = 0
    for d in diagrams:
        row = _owned_flowchart(d.flowchart_id)
        if row is not None:
            apply_sharing(row, "private")
            kept += 1
    work.purge_deck_images(deck)
    LectureDiagram.query.filter_by(deck_id=deck.deck_id).delete()
    LectureSlide.query.filter_by(deck_id=deck.deck_id).delete()
    apply_sharing(deck, "private")
    deck.deleted_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"deleted": True, "diagrams_kept_private": kept}), 200


# --- slides --------------------------------------------------------------------------------------


@lecture_decks_bp.route("/lecture-decks/<deck_id>/slides/<int:page>/image", methods=["GET"])
@require_auth
def slide_image(deck_id, page):
    deck = _deck_or_none(deck_id)
    slide = _slide_or_none(deck, page) if deck else None
    got = get_store().get(slide.image_id, owner_id=g.user_id) if slide else None
    if not got:
        return _error(404, "Not found")
    return jsonify({"image_data_url": to_data_url(*got), "image_mime": got[1]}), 200


def _queue(job_type, payload):
    from backend.models import Job

    job = Job(type=job_type, payload=json.dumps(payload), status="queued", owner_id=g.user_id)
    db.session.add(job)
    db.session.commit()
    run_inline_if_enabled(job)
    return job


def _recent(dt):
    return dt is not None and datetime.utcnow() - dt < timedelta(seconds=JOB_TIMEOUT_SECONDS)


@lecture_decks_bp.route("/lecture-decks/<deck_id>/slides/<int:page>/detect", methods=["POST"])
@require_auth
def detect_slide(deck_id, page):
    """Find the circuits on one slide (a job). Draft boxes appear on the slide when it finishes."""
    deck = _deck_or_none(deck_id)
    slide = _slide_or_none(deck, page) if deck else None
    if not slide:
        return _error(404, "Slide not found")
    if slide.status == "finding" and _recent(deck.updated_at):
        return _error(409, "Circuits are already being looked for on this slide")
    if not circuit_ai_allowed():
        return _error(429, "You have used the AI model a lot in the last hour. Please wait a while, or draw the boxes by hand.")
    slide.status = "finding"
    slide.detect_error = None
    deck.updated_at = datetime.utcnow()
    db.session.commit()
    job = _queue("detect_lecture_slide", {"deck_id": deck.deck_id, "page": page})
    return jsonify({"job_id": job.id, "status": job.status}), 201


@lecture_decks_bp.route("/lecture-decks/<deck_id>/slides/<int:page>/boxes", methods=["PUT"])
@require_auth
def save_boxes(deck_id, page):
    """Replace the boxes on one slide: {boxes: [{diagram_id?, box}], confirm?}.

    A box with a known diagram_id that moved is read again from scratch (what was read from the old
    box is dropped). Boxes left out are removed; a removed box's confirmed STEM image is kept.
    confirm=true marks the slide's boxes as checked by the TA.
    """
    deck = _deck_or_none(deck_id)
    slide = _slide_or_none(deck, page) if deck else None
    if not slide:
        return _error(404, "Slide not found")
    data = request.get_json(silent=True) or {}
    boxes = data.get("boxes")
    if not isinstance(boxes, list):
        return _error(400, "boxes must be a list")
    if len(boxes) > MAX_BOXES_PER_SLIDE:
        return _error(400, f"At most {MAX_BOXES_PER_SLIDE} boxes on one slide")

    store = get_store()
    existing = {d.diagram_id: d for d in LectureDiagram.query.filter_by(deck_id=deck.deck_id, page=page).all()}
    keep = set()
    try:
        for b in boxes:
            if not isinstance(b, dict):
                raise ValueError("Each box is an object with a box field.")
            box = clean_box(b.get("box"))
            d = existing.get(b.get("diagram_id") or "")
            if d is None:
                db.session.add(work.new_diagram(deck, page, box, "drawn"))
                continue
            keep.add(d.diagram_id)
            old = json.loads(d.box_json)
            if any(abs(a - v) > 2 for a, v in zip(box, old)):
                d.box_json = json.dumps(box)
                # A box the person moved is theirs now. Finding circuits again replaces only untouched
                # found boxes, so it must not look untouched.
                d.origin = "drawn"
                d.status = "draft"
                d.reviewed = False
                d.attempts = 0
                d.error = None
                d.result_json = None
                d.slide_hash = None
                store.delete(d.crop_image_id)
                d.crop_image_id = None
    except ValueError as e:
        db.session.rollback()
        return _error(400, str(e))
    for diagram_id in existing.keys() - keep:
        store.delete(existing[diagram_id].crop_image_id)
        db.session.delete(existing[diagram_id])
    if data.get("confirm"):
        slide.status = "confirmed"
    deck.updated_at = datetime.utcnow()
    db.session.commit()
    diagrams = LectureDiagram.query.filter_by(deck_id=deck.deck_id, page=page).order_by(LectureDiagram.id).all()
    return jsonify({"page": page, "status": slide.status,
                    "diagrams": [serialize_diagram(d, slide.content_hash) for d in diagrams]}), 200


# --- diagrams ------------------------------------------------------------------------------------


@lecture_decks_bp.route("/lecture-decks/<deck_id>/diagrams/<diagram_id>", methods=["GET"])
@require_auth
def get_diagram(deck_id, diagram_id):
    deck = _deck_or_none(deck_id)
    d = _diagram_or_none(deck, diagram_id) if deck else None
    if not d:
        return _error(404, "Diagram not found")
    slide = _slide_or_none(deck, d.page)
    return jsonify(serialize_diagram(d, slide.content_hash if slide else None, full=True)), 200


@lecture_decks_bp.route("/lecture-decks/<deck_id>/diagrams/<diagram_id>/image", methods=["GET"])
@require_auth
def diagram_image(deck_id, diagram_id):
    deck = _deck_or_none(deck_id)
    d = _diagram_or_none(deck, diagram_id) if deck else None
    got = get_store().get(d.crop_image_id, owner_id=g.user_id) if d and d.crop_image_id else None
    if not got:
        return _error(404, "Not found")
    return jsonify({"image_data_url": to_data_url(*got), "image_mime": got[1]}), 200


@lecture_decks_bp.route("/lecture-decks/<deck_id>/diagrams/<diagram_id>/process", methods=["POST"])
@require_auth
def process_diagram(deck_id, diagram_id):
    """Read the circuit in one box (a job). Each box gets at most two reads; moving it starts again."""
    deck = _deck_or_none(deck_id)
    d = _diagram_or_none(deck, diagram_id) if deck else None
    if not d:
        return _error(404, "Diagram not found")
    if d.status == "processing" and _recent(d.updated_at):
        return _error(409, "This box is already being read")
    if d.attempts >= work.MAX_ATTEMPTS:
        return _error(409, "This box has been read twice. Move or redraw the box to try again, "
                           "or enter the circuit by hand.", attempts=d.attempts)
    if not circuit_ai_allowed():
        return _error(429, "You have used the AI model a lot in the last hour. Please wait a while and try again.")
    d.status = "processing"
    d.attempts += 1
    d.error = None
    db.session.commit()
    job = _queue("process_lecture_diagram", {"deck_id": deck.deck_id, "diagram_id": d.diagram_id})
    return jsonify({"job_id": job.id, "status": job.status}), 201


def _text(data, name, limit):
    v = data[name]
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ValueError(f"{name} must be text")
    if len(v) > limit:
        raise ValueError(f"{name} can be at most {limit} characters")
    return v


@lecture_decks_bp.route("/lecture-decks/<deck_id>/diagrams/<diagram_id>", methods=["PATCH"])
@require_auth
def update_diagram(deck_id, diagram_id):
    """Save the TA's review: {reviewed?, title?, short_alt?, summary?, json_data?}.

    json_data (a circuit, as saved by the editor) rebuilds every view from its netlist; it also lets
    the TA enter a circuit by hand when reading failed. Editing a confirmed diagram asks for it to
    be confirmed again.
    """
    deck = _deck_or_none(deck_id)
    d = _diagram_or_none(deck, diagram_id) if deck else None
    if not d:
        return _error(404, "Diagram not found")
    if d.status == "processing":
        return _error(409, "Wait until the box has been read")
    data = request.get_json(silent=True) or {}
    result = _result(d) or {}
    changed = False
    try:
        for name, limit in (("title", MAX_TITLE), ("short_alt", MAX_ALT), ("summary", MAX_SUMMARY)):
            if name in data:
                result[name] = _text(data, name, limit)
                changed = True
    except ValueError as e:
        return _error(400, str(e))
    if "json_data" in data:
        try:
            result["json_data"] = circuit_json_for_save(data["json_data"], (result or {}).get("json_data"),
                                                        render=False)
        except _CircuitRejected as e:
            return circuit_error(e)
        changed = True
    if changed:
        d.result_json = json.dumps(result)
        d.error = None
        if d.status in ("confirmed", "draft", "error"):
            d.status = "done"
        slide = _slide_or_none(deck, d.page)
        d.slide_hash = slide.content_hash if slide else d.slide_hash
    if "reviewed" in data:
        d.reviewed = bool(data["reviewed"])
    db.session.commit()
    slide = _slide_or_none(deck, d.page)
    return jsonify(serialize_diagram(d, slide.content_hash if slide else None, full=True)), 200


def _diagram_sharing(deck):
    """Confirmed diagrams follow the deck: reachable by link while the deck is shared, else private."""
    return "private" if current_sharing(deck) == "private" else "link"


@lecture_decks_bp.route("/lecture-decks/<deck_id>/diagrams/<diagram_id>/confirm", methods=["POST"])
@require_auth
def confirm_diagram(deck_id, diagram_id):
    """Save the diagram as its own STEM image (or update the one it already has).

    Answers 409, saving nothing, when part of it is missing, and lists what (circuit, short_alt,
    summary), so nothing is dropped silently.
    """
    from backend.circuits.storage import circuit_of

    deck = _deck_or_none(deck_id)
    d = _diagram_or_none(deck, diagram_id) if deck else None
    if not d:
        return _error(404, "Diagram not found")
    if d.status == "processing":
        return _error(409, "Wait until the box has been read")
    result = _result(d) or {}
    missing = []
    if circuit_of(result.get("json_data")) is None:
        missing.append("circuit")
    if not (result.get("short_alt") or "").strip():
        missing.append("short_alt")
    if not (result.get("summary") or "").strip():
        missing.append("summary")
    if missing:
        names = {"circuit": "the circuit", "short_alt": "the short alt text", "summary": "the long description"}
        return _error(409, "This diagram can't be saved yet. Missing: " + ", ".join(names[m] for m in missing) + ".",
                      missing=missing)

    row = _owned_flowchart(d.flowchart_id)
    try:
        json_data = circuit_json_for_save(result["json_data"], row.json_data if row else None)
    except _CircuitRejected as e:
        return circuit_error(e)

    created = row is None
    if created:
        row = Flowchart(flowchart_id=str(uuid.uuid4()), owner_id=g.user_id, json_data="{}",
                        flowchart_type=CIRCUIT_TYPE)
        db.session.add(row)
    row.json_data = json.dumps(json_data)
    row.title = (result.get("title") or "").strip() or f"{deck.title} - slide {d.page}"
    row.short_alt = result["short_alt"]
    row.summary = result["summary"]
    # The STEM image gets its own copy of the crop, so editing or deleting its image never
    # touches the deck's crop.
    if not row.image_id and d.crop_image_id:
        got = get_store().get(d.crop_image_id, owner_id=g.user_id)
        if got:
            row.image_id = get_store().put(g.user_id, got[0], got[1])
            row.image_mime = got[1]
    apply_sharing(row, _diagram_sharing(deck))
    row.image_public = bool(deck.image_public)
    d.flowchart_id = row.flowchart_id
    d.status = "confirmed"
    d.reviewed = True
    db.session.commit()
    slide = _slide_or_none(deck, d.page)
    return jsonify({
        "diagram": serialize_diagram(d, slide.content_hash if slide else None),
        "flowchart_id": row.flowchart_id,
        "created": created,
    }), (201 if created else 200)


# --- sharing -----------------------------------------------------------------------------------


@lecture_decks_bp.route("/lecture-decks/<deck_id>/sharing", methods=["PUT"])
@require_auth
def share_deck(deck_id):
    """{sharing: public | link | private, image_public?}. Confirmed diagrams follow: reachable by
    link while the deck is shared, private when it is not, and their crops are shown to students
    only with image_public."""
    deck = _deck_or_none(deck_id)
    if not deck:
        return _error(404, "Deck not found")
    data = request.get_json(silent=True) or {}
    sharing = data.get("sharing", current_sharing(deck))
    if sharing not in SHARING_STATES:
        return _error(400, "sharing must be 'public', 'link', or 'private'")
    apply_sharing(deck, sharing)
    if "image_public" in data:
        deck.image_public = bool(data["image_public"])
    for d in LectureDiagram.query.filter_by(deck_id=deck.deck_id, status="confirmed").all():
        row = _owned_flowchart(d.flowchart_id)
        if row is not None:
            apply_sharing(row, _diagram_sharing(deck))
            row.image_public = bool(deck.image_public)
    db.session.commit()
    return jsonify(serialize_deck(deck)), 200


@lecture_decks_bp.route("/d/<public_slug>", methods=["GET"])
def public_deck(public_slug):
    """The student page: the deck's title and each confirmed diagram with a link to its own page.
    Crops are listed only when the owner chose to show them."""
    deck = (LectureDeck.query.filter_by(public_slug=public_slug, is_published=True)
            .filter(LectureDeck.deleted_at.is_(None)).first())
    if not deck:
        return _error(404, "Not found")
    out = []
    diagrams = (LectureDiagram.query.filter_by(deck_id=deck.deck_id, status="confirmed")
                .order_by(LectureDiagram.page, LectureDiagram.id).all())
    for d in diagrams:
        row = (Flowchart.query.filter_by(flowchart_id=d.flowchart_id, owner_id=deck.owner_id, is_published=True)
               .filter(Flowchart.deleted_at.is_(None)).first()) if d.flowchart_id else None
        if row is None or not row.public_slug:
            continue
        has_image = bool(row.image_public and row.image_id)
        out.append({
            "diagram_id": d.diagram_id,
            "page": d.page,
            "kind": d.kind,
            "title": row.title,
            "short_alt": row.short_alt,
            "public_slug": row.public_slug,
            "image_endpoint": f"/p/{row.public_slug}/image" if has_image else None,
        })
    slides = LectureSlide.query.filter_by(deck_id=deck.deck_id).count()
    return jsonify({"title": deck.title, "slides": slides, "diagrams": out,
                    "updated_at": _iso(deck.updated_at)}), 200


# --- the slides changed: check, re-pull, apply ------------------------------------------------


def _pages_with_diagrams(deck):
    return sorted({d.page for d in LectureDiagram.query.filter_by(deck_id=deck.deck_id).all()})


@lecture_decks_bp.route("/lecture-decks/<deck_id>/check", methods=["GET"])
@require_auth
def check_deck(deck_id):
    """For a deck made from a link: have the slides with diagrams changed? Cached for
    DECK_CHECK_MINUTES (10); ?force=1 checks now."""
    deck = _deck_or_none(deck_id)
    if not deck:
        return _error(404, "Deck not found")
    if deck.source_kind != "link" or not deck.source_url:
        return jsonify({"status": "not_linked"}), 200
    fresh = deck.checked_at and datetime.utcnow() - deck.checked_at < timedelta(minutes=_int_env("DECK_CHECK_MINUTES", 10))
    if deck.check_json and fresh and request.args.get("force") != "1":
        return jsonify(json.loads(deck.check_json)), 200
    if not quota.within(g.user_id, (CHECK_JOB_TYPE,), _int_env("DECK_CHECKS_PER_HOUR", 30)):
        return _error(429, "The slides were checked a lot in the last hour. Please wait a while.")
    quota.record(g.user_id, CHECK_JOB_TYPE, {"deck_id": deck.deck_id})
    try:
        rendered, _ = _render_upload_or_link(url=deck.source_url)
        now = {s.page: s.hash for s in rendered}
        then = {s.page: s.content_hash for s in LectureSlide.query.filter_by(deck_id=deck.deck_id).all()}
        changed = [p for p in _pages_with_diagrams(deck) if now.get(p) != then.get(p)]
        result = {"status": "changed" if changed else "unchanged", "changed_slides": changed,
                  "slide_count": {"then": len(then), "now": len(now)}}
    except DeckError as e:  # written for the person
        result = {"status": "unreachable", "message": str(e), "changed_slides": []}
    except Exception:
        log.exception("Checking deck %s for changes failed", deck.deck_id)
        result = {"status": "unreachable", "message": "The slides could not be checked just now.",
                  "changed_slides": []}
    deck.checked_at = datetime.utcnow()
    result["checked_at"] = _iso(deck.checked_at)
    deck.check_json = json.dumps(result)
    db.session.commit()
    return jsonify(result), 200


@lecture_decks_bp.route("/lecture-decks/<deck_id>/resync", methods=["POST"])
@require_auth
def prepare_resync(deck_id):
    """Pull the new version of the slides (multipart `file`, or the deck's link) and suggest where
    each slide with diagrams went. Nothing changes until POST .../resync/apply."""
    deck = _deck_or_none(deck_id)
    if not deck:
        return _error(404, "Deck not found")
    if not _render_allowed("resync", deck.deck_id):
        return _error(429, "You have pulled a lot of slides in the last hour. Please wait a while and try again.")
    try:
        data, filename = _read_pdf_upload()
        if data is None and not (deck.source_kind == "link" and deck.source_url):
            return _error(400, "Upload the new PDF of the slides")
        rendered, fetched_name = _render_upload_or_link(data, None if data is not None else deck.source_url)
    except DeckError as e:
        return _error(400, str(e))

    work.discard_pending(deck)
    stored = work.store_rendered(g.user_id, rendered)
    old = [{"page": s.page, "hash": s.content_hash, "dhash": s.dhash}
           for s in LectureSlide.query.filter_by(deck_id=deck.deck_id).all()]
    suggestions = suggest_mapping(old, stored, _pages_with_diagrams(deck))
    deck.pending_json = json.dumps({
        "slides": stored,
        "source_name": (filename or fetched_name or deck.source_name or "")[:255],
        "uploaded": data is not None,
        "suggestions": suggestions,
    })
    db.session.commit()
    return jsonify({"slides": len(stored), "suggestions": suggestions,
                    "unchanged": all(not s["changed"] for s in suggestions)
                    and len(stored) == len(old)}), 200


@lecture_decks_bp.route("/lecture-decks/<deck_id>/resync", methods=["DELETE"])
@require_auth
def cancel_resync(deck_id):
    deck = _deck_or_none(deck_id)
    if not deck:
        return _error(404, "Deck not found")
    work.discard_pending(deck)
    db.session.commit()
    return jsonify({"discarded": True}), 200


@lecture_decks_bp.route("/lecture-decks/<deck_id>/resync/apply", methods=["POST"])
@require_auth
def apply_resync(deck_id):
    """Switch to the pulled slides: {mapping: [{old, new (or null), changed}], find_on?: [pages]}.

    Boxes on slides that did not change keep everything (reviewed, confirmed). Boxes on a changed
    slide move with it and are read again; boxes whose slide is gone (new = null) are removed (their
    confirmed STEM images are kept). find_on lists new slides to look for circuits on.
    """
    deck = _deck_or_none(deck_id)
    if not deck:
        return _error(404, "Deck not found")
    if not deck.pending_json:
        return _error(409, "There is no new version of the slides waiting. Pull the slides again.")
    pending = json.loads(deck.pending_json)
    new_pages = {s["page"] for s in pending["slides"]}
    data = request.get_json(silent=True) or {}
    mapping = data.get("mapping")
    if mapping is None:
        mapping = pending.get("suggestions", [])
    find_on = data.get("find_on") or []
    try:
        by_old = {}
        for m in mapping:
            old_page = int(m["old"])
            new_page = None if m.get("new") is None else int(m["new"])
            if new_page is not None and new_page not in new_pages:
                return _error(400, f"Slide {new_page} is not in the new version of the deck.")
            by_old[old_page] = {"new": new_page, "changed": bool(m.get("changed", True))}
        find_on = {int(p) for p in find_on}
    except (TypeError, ValueError, KeyError):
        return _error(400, "mapping entries are {old, new, changed} with slide numbers, and find_on is a list "
                           "of slide numbers")

    store = get_store()
    changed_targets, unchanged_targets = set(), set()
    for d in LectureDiagram.query.filter_by(deck_id=deck.deck_id).all():
        m = by_old.get(d.page)
        if m is None or m["new"] is None:
            store.delete(d.crop_image_id)
            db.session.delete(d)
            continue
        d.page = m["new"]
        if m["changed"]:
            changed_targets.add(d.page)
            d.status = "draft"
            d.reviewed = False
            d.attempts = 0
            d.error = None
            d.result_json = None
            store.delete(d.crop_image_id)
            d.crop_image_id = None
        else:
            unchanged_targets.add(d.page)

    for s in LectureSlide.query.filter_by(deck_id=deck.deck_id).all():
        store.delete(s.image_id)
        db.session.delete(s)
    db.session.flush()
    for s in pending["slides"]:
        page = s["page"]
        status = "new"
        if page in changed_targets:
            status = "found"  # boxes carried over; the TA checks them again
        elif page in unchanged_targets:
            status = "confirmed"
        db.session.add(LectureSlide(
            deck_id=deck.deck_id, page=page, image_id=s["image_id"], width=s["width"], height=s["height"],
            content_hash=s["hash"], dhash=s["dhash"], status=status,
        ))
    deck.source_hash = work.deck_hash([s["hash"] for s in pending["slides"]])
    if pending.get("source_name"):
        deck.source_name = pending["source_name"]
    deck.pending_json = None
    deck.check_json = None
    deck.checked_at = None
    db.session.commit()
    return jsonify({**serialize_deck(deck, detail=True),
                    "find_on": sorted(p for p in find_on if p in new_pages and p not in changed_targets)}), 200
