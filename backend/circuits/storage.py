"""How a circuit is stored in a `flowchart` row's `json_data`, and the check every save goes through.

    {
      "nodes": [...], "edges": [...],      # FlowchartData projection of the IR (search, cards, exports)
      "circuit": {
        "version": 1,
        "netlist": {...},                  # the source of truth, and the only part a client may change
        "ir": {...}, "validation": {...}, "logic": {...}, "latex": {...}, "tactile": {...},
        "render": {...}, "description": {...}, "meta": {...}
      }
    }

`prepare_for_save` takes what a client sent, keeps only the netlist (plus the description text),
checks it, and rebuilds everything else in code. So a client can never store its own SVG, truth
table or rendered image.
"""

import json

from pydantic import ValidationError

from backend.circuits.pipeline import deterministic_views
from backend.circuits.render import render_document
from backend.circuits.schemas import (
    CircuitIR,
    ConvertMeta,
    ConvertResponse,
    Description,
    Netlist,
    RenderResult,
)
from backend.circuits.validate import normalize_netlist, validate_netlist

CIRCUIT_TYPE = "circuit"
VERSION = 1

# Limits on a netlist sent by a client (an extraction is well inside them).
MAX_NETLIST_JSON = 64 * 1024
MAX_INPUTS = 32
MAX_GATES = 100
MAX_OUTPUTS = 32
MAX_NAME = 40
MAX_TITLE = 200
MAX_NOTES = 20
MAX_NOTE = 300
MAX_WIDTH = 32
MAX_DESCRIPTION_FIELD = 4000

# Abstract layout units -> projection pixels.
_SCALE = 80.0


class CircuitDataError(ValueError):
    """The circuit cannot be saved. `problems` are shown to the person."""

    def __init__(self, problems: list[str]):
        super().__init__(" ".join(problems))
        self.problems = problems


def _field(loc) -> str:
    return ".".join(str(p) for p in loc) or "netlist"


def _limits(n: Netlist) -> list[str]:
    problems = []
    if len(n.inputs) > MAX_INPUTS:
        problems.append(f"A circuit can have at most {MAX_INPUTS} inputs.")
    if len(n.gates) > MAX_GATES:
        problems.append(f"A circuit can have at most {MAX_GATES} gates and blocks.")
    if len(n.outputs) > MAX_OUTPUTS:
        problems.append(f"A circuit can have at most {MAX_OUTPUTS} outputs.")
    names = list(n.inputs) + [o.name for o in n.outputs] + [g.id for g in n.gates]
    names += [s for g in n.gates for s in g.inputs] + [o.source for o in n.outputs]
    if any(len(x) > MAX_NAME for x in names):
        problems.append(f"Signal and part names can be at most {MAX_NAME} characters.")
    if any(len(p) > MAX_NAME for g in n.gates for p in (g.pins or [])):
        problems.append(f"Pin names can be at most {MAX_NAME} characters.")
    if any(g.label and len(g.label) > MAX_TITLE for g in n.gates):
        problems.append(f"Part labels can be at most {MAX_TITLE} characters.")
    if any((g.width or 1) > MAX_WIDTH or (g.width or 1) < 1 for g in n.gates):
        problems.append(f"Block widths must be between 1 and {MAX_WIDTH} bits.")
    if n.title and len(n.title) > MAX_TITLE:
        problems.append(f"The title can be at most {MAX_TITLE} characters.")
    if len(n.notes) > MAX_NOTES or any(len(x) > MAX_NOTE for x in n.notes):
        problems.append(f"Keep notes to {MAX_NOTES} lines of at most {MAX_NOTE} characters.")
    return problems


def parse_netlist(data) -> Netlist:
    """Check a netlist sent by a client. Raises CircuitDataError with readable problems."""
    if not isinstance(data, dict):
        raise CircuitDataError(["circuit.netlist must be an object."])
    if len(json.dumps(data)) > MAX_NETLIST_JSON:
        raise CircuitDataError([f"The netlist is larger than {MAX_NETLIST_JSON // 1024} KB."])
    base = {"is_logic_circuit": True, "source_style": "unknown", "confidence": 1.0, "notes": []}
    try:
        netlist = Netlist.model_validate({**base, **data})
    except ValidationError as e:
        raise CircuitDataError([f"{_field(err['loc'])}: {err['msg']}." for err in e.errors()]) from e
    problems = _limits(netlist)
    if problems:
        raise CircuitDataError(problems)
    netlist = normalize_netlist(netlist, rename=False)
    report = validate_netlist(netlist)
    if report.errors:
        raise CircuitDataError(report.errors)
    return netlist


def project_flowchart(ir: CircuitIR) -> tuple[list[dict], list[dict]]:
    """Nodes and edges in the FlowchartData shape, so code that only knows flowcharts still works."""
    if not ir.nodes:
        return [], []
    top = max(n.y for n in ir.nodes)
    left = min(n.x for n in ir.nodes)
    nodes = []
    for n in ir.nodes:
        if n.role == "gate":
            label, shape, w, h = f"{n.label} ({n.type_name or n.gate_type})", "rectangle", 140, 60
        else:
            label, shape, w, h = n.label, "ellipse", 80, 40
        cx = (n.x - left) * _SCALE + 100
        cy = (top - n.y) * _SCALE + 60
        nodes.append({
            "id": n.id,
            "label": label,
            "shape": shape,
            "coordinates": [[round(cx - w / 2, 1), round(cy - h / 2, 1)], [round(cx + w / 2, 1), round(cy + h / 2, 1)]],
        })
    edges = []
    for e in ir.edges:
        edge = {"id": e.id, "source": e.source, "destination": e.target}
        if e.pin_name:
            edge["label"] = e.pin_name
        edges.append(edge)
    return nodes, edges


def to_json_data(result: ConvertResponse) -> dict:
    nodes, edges = project_flowchart(result.ir)
    return {
        "nodes": nodes,
        "edges": edges,
        "circuit": {
            "version": VERSION,
            "netlist": result.netlist.model_dump(mode="json"),
            "ir": result.ir.model_dump(mode="json"),
            "validation": result.validation.model_dump(mode="json"),
            "logic": result.logic.model_dump(mode="json"),
            "latex": result.latex.model_dump(mode="json"),
            "tactile": result.tactile.model_dump(mode="json"),
            "render": result.render.model_dump(mode="json"),
            "description": result.description.model_dump(mode="json"),
            "meta": result.meta.model_dump(mode="json"),
        },
    }


def circuit_of(json_data) -> dict | None:
    if isinstance(json_data, dict) and isinstance(json_data.get("circuit"), dict):
        return json_data["circuit"]
    return None


def stored_netlist(json_data) -> Netlist | None:
    c = circuit_of(json_data)
    if not c:
        return None
    try:
        return Netlist.model_validate(c.get("netlist"))
    except ValidationError:
        return None


def _description(sent, previous, netlist, logic) -> Description:
    for candidate in (sent, previous):
        if isinstance(candidate, dict):
            try:
                d = Description.model_validate(candidate)
            except ValidationError:
                continue
            if all(len(v) <= MAX_DESCRIPTION_FIELD for v in d.model_dump().values()):
                return d
    from backend.circuits.describe import template_description

    return template_description(netlist, logic)


def _meta(previous, sent) -> dict:
    for candidate in (previous, sent):
        if isinstance(candidate, dict):
            try:
                return ConvertMeta.model_validate(candidate).model_dump(mode="json")
            except ValidationError:
                continue
    return ConvertMeta(provider="none", model="none", extraction_attempts=0, description_fallback=True,
                       timings_ms={}).model_dump(mode="json")


def prepare_for_save(json_data, previous_json_data=None, render: bool = True) -> dict:
    """The json_data to store for a circuit row, rebuilt from the netlist the client sent.

    Kept from the client: the netlist (checked) and the description text. Kept from the previous
    save: the rendered preview, when the netlist did not change, and the extraction metadata.
    Everything else is recomputed here. With render=False a changed netlist is not compiled with
    TeX (for previews while editing). Raises CircuitDataError.
    """
    sent = circuit_of(json_data)
    if sent is None:
        raise CircuitDataError(["json_data.circuit is missing; a circuit is saved from its netlist."])
    netlist = parse_netlist(sent.get("netlist"))
    report = validate_netlist(netlist)
    ir, logic, tactile, latex = deterministic_views(netlist)

    prev = circuit_of(previous_json_data) or {}
    prev_netlist = stored_netlist(previous_json_data)
    def fresh() -> RenderResult:
        if not render:
            return RenderResult(available=False, error="The preview image is made when the circuit is saved.")
        return render_document(latex.document)

    rendered = None
    if prev_netlist is not None and prev_netlist == netlist and isinstance(prev.get("render"), dict):
        try:
            kept = RenderResult.model_validate(prev["render"])
            rendered = kept if kept.available else None  # try again if it never rendered
        except ValidationError:
            pass
    if rendered is None:
        rendered = fresh()

    result = ConvertResponse(
        netlist=netlist,
        ir=ir,
        validation=report,
        logic=logic,
        latex=latex,
        description=_description(sent.get("description"), prev.get("description"), netlist, logic),
        render=rendered,
        tactile=tactile,
        meta=ConvertMeta.model_validate(_meta(prev.get("meta"), sent.get("meta"))),
    )
    return to_json_data(result)


def long_description_sections(d: Description) -> dict:
    """The description as StemAccess long-description sections (same keys the editor uses)."""
    return {
        "purpose": {"text": d.purpose, "included": True},
        "structure": {"text": d.structure, "included": True},
        "keyComponents": {"text": d.key_components, "included": True},
        "traversal": {"text": d.traversal, "included": True},
        "mainTakeaway": {"text": d.main_takeaway, "included": True},
    }
