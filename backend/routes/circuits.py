"""Logic circuits: read one from an image, change one in words, and preview an edited netlist.

Reading and changing run as jobs (the same jobs table and GET /jobs/<id> as every other job).
Nothing here saves a circuit: that is POST or PUT /flowcharts with flowchart_type "circuit",
which rebuilds every view from the netlist.

Circuits need an account. The model comes from LLM_MODEL_CIRCUIT on the server, never from a
request, and each person gets a rolling hourly allowance of AI calls, counted from the jobs table
(backend/jobs/quota.py) so it holds across instances.
"""
import base64
import json
import os

from flask import Blueprint, g, jsonify, request

from backend.auth import require_auth
from backend.db import db
from backend.jobs import quota
from backend.jobs.retention import purge_quietly
from backend.models import Job
from backend.routes.api import CIRCUIT_TYPE, get_owned_flowchart_or_404
from backend.routes.jobs import run_inline_if_enabled

circuits_bp = Blueprint("circuits", __name__)

CIRCUIT_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
CIRCUIT_AI_JOB_TYPES = ("process_circuit", "edit_circuit")


def _int_env(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def max_circuit_image_bytes():
    """Read per request so the limit can be changed without a restart and tested."""
    return _int_env("MAX_CIRCUIT_IMAGE_BYTES", 10 * 1024 * 1024)


def circuit_jobs_per_hour():
    return _int_env("CIRCUIT_JOBS_PER_HOUR", 30)


def _error(status, msg, **extra):
    return jsonify({"error": msg, **extra}), status


def _allowed():
    """One shared hourly allowance for reading and changing circuits (lecture decks have their own)."""
    return quota.within(g.user_id, CIRCUIT_AI_JOB_TYPES, circuit_jobs_per_hour())


def _queue(job_type, payload):
    job = Job(type=job_type, payload=json.dumps(payload), status="queued", owner_id=g.user_id)
    db.session.add(job)
    db.session.commit()
    run_inline_if_enabled(job)
    return jsonify({"job_id": job.id, "status": job.status}), 201


@circuits_bp.route("/circuits/options", methods=["GET"])
def circuit_options():
    """What circuit reading can do on this deployment (public; reveals only the model name)."""
    from backend.circuits.blocks import ALL_TYPES
    from backend.circuits.model import provider_status
    from backend.circuits.render import find_engine

    try:
        status = provider_status()
    except RuntimeError:
        status = {"available": False, "model": None}
    return jsonify({
        "available": status["available"],
        "model": status["model"],
        "render": find_engine() is not None,
        "types": list(ALL_TYPES),
        "max_image_bytes": max_circuit_image_bytes(),
    }), 200


@circuits_bp.route("/jobs/process-circuit", methods=["POST"])
@require_auth
def enqueue_process_circuit():
    """Read a circuit from an image. Form field `file`: PNG, JPEG, WebP or GIF."""
    file = request.files.get("file")
    if not file or not file.filename:
        return _error(400, "No file provided")
    if file.mimetype not in CIRCUIT_IMAGE_TYPES:
        return _error(400, "Upload a PNG, JPEG, WebP or GIF image")

    limit = max_circuit_image_bytes()
    img_bytes = file.read(limit + 1)
    if not img_bytes:
        return _error(400, "Empty file")
    if len(img_bytes) > limit:
        return _error(413, f"Image is larger than {max(limit // (1024 * 1024), 1)} MB")

    if not _allowed():
        return _error(429, "You have read a lot of circuits in the last hour. Please wait a while and try again.")

    purge_quietly()
    return _queue("process_circuit", {
        "image_b64": base64.b64encode(img_bytes).decode("ascii"),
        "image_mime": file.mimetype,
    })


@circuits_bp.route("/flowcharts/<flowchart_id>/circuit/edit", methods=["POST"])
@require_auth
def enqueue_edit_circuit(flowchart_id):
    """Change a circuit with an instruction in words. Body: {instruction, netlist?}.

    `netlist` is the editor's current, possibly unsaved, netlist; without it the saved one is used.
    The result is not saved until the person saves it.
    """
    from backend.circuits.jobs import CircuitJobError, check_instruction
    from backend.circuits.storage import CircuitDataError, circuit_of, parse_netlist

    r = get_owned_flowchart_or_404(flowchart_id)
    if not r:
        return _error(404, "Flowchart not found")
    if r.flowchart_type != CIRCUIT_TYPE:
        return _error(400, "Only circuits can be changed this way")

    data = request.get_json(silent=True) or {}
    try:
        instruction = check_instruction(data.get("instruction"))
    except CircuitJobError as e:
        return _error(400, str(e))

    netlist = data.get("netlist")
    if netlist is None:
        netlist = (circuit_of(json.loads(r.json_data or "{}")) or {}).get("netlist")
    try:
        netlist = parse_netlist(netlist).model_dump(mode="json")
    except CircuitDataError as e:
        return _error(400, "The circuit to change has problems: " + " ".join(e.problems), problems=e.problems)

    if not _allowed():
        return _error(429, "You have changed a lot of circuits in the last hour. Please wait a while and try again.")

    return _queue("edit_circuit", {"flowchart_id": r.flowchart_id, "netlist": netlist, "instruction": instruction})


@circuits_bp.route("/circuits/preview", methods=["POST"])
@require_auth
def preview_circuit():
    """Every view rebuilt from an edited netlist, without saving. Body: {json_data} as it would be
    saved (json_data.circuit.netlist is what counts), plus optional flowchart_id so an unchanged
    netlist keeps the saved preview image."""
    from backend.routes.api import _CircuitRejected, circuit_error, circuit_json_for_save

    data = request.get_json(silent=True) or {}
    previous = None
    if data.get("flowchart_id"):
        r = get_owned_flowchart_or_404(str(data["flowchart_id"]))
        if r and r.flowchart_type == CIRCUIT_TYPE:
            previous = r.json_data
    try:
        json_data = circuit_json_for_save(data.get("json_data"), previous, render=False)
    except _CircuitRejected as e:
        return circuit_error(e)
    return jsonify({"json_data": json_data}), 200
