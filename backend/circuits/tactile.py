"""IR -> tactile SVG (schematic page + facing key page) for Swell Touch Paper.

Built only from the `CircuitIR` (plus `LogicAnalysis` for the key). The drawing is
first made as a list of primitives with bounding boxes; `check_tactile` verifies
them against the style guide rules in `tactile_spec`, and only then are they written
as SVG. A schematic that cannot be made compliant is not emitted.
"""

from __future__ import annotations

import itertools
import logging
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from backend.circuits import blocks
from backend.circuits import tactile_spec as sp
from backend.circuits.braille import to_braille_notes
from backend.circuits.schemas import CircuitIR, IRNode, LogicAnalysis, TactileResult

log = logging.getLogger(__name__)

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in pt, y down
TOL = 0.05


# --- Primitives --------------------------------------------------------------------


@dataclass
class Prim:
    kind: str  # rect | line | polyline | circle | text
    role: str  # gate | gate_type | bubble | terminal | wire | junction | leader | mark | braille | print
    owner: str | None = None  # component id for gates/labels, "net:<id>" for wires
    bbox: Box = (0.0, 0.0, 0.0, 0.0)
    stroke: str = "none"
    stroke_w: float = 0.0
    fill: str = "none"
    dash: str | None = None
    pts: list[tuple[float, float]] = field(default_factory=list)
    shape: tuple = ()  # rect: x, y, w, h (centre line); circle: cx, cy, r (centre line)
    text: str = ""
    size: float = 0.0
    family: str = ""
    anchor: str = "start"
    xy: tuple[float, float] = (0.0, 0.0)  # text baseline origin
    leading: float = 0.0
    color: str = sp.COLOR_RAISED
    transform: str = ""
    rotate: float = 0.0

    def segments(self) -> list[Box]:
        """Axis-aligned boxes of the straight pieces of a line or polyline (stroke included)."""
        h = self.stroke_w / 2
        out = []
        for (ax, ay), (bx, by) in zip(self.pts, self.pts[1:]):
            out.append((min(ax, bx) - h, min(ay, by) - h, max(ax, bx) + h, max(ay, by) + h))
        return out


def _overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] - TOL and b[0] < a[2] - TOL and a[1] < b[3] - TOL and b[1] < a[3] - TOL


def _gap(a: Box, b: Box) -> float:
    dx = max(b[0] - a[2], a[0] - b[2], 0.0)
    dy = max(b[1] - a[3], a[1] - b[3], 0.0)
    return (dx * dx + dy * dy) ** 0.5


def _union(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _shrink(b: Box, d: float) -> Box:
    return (b[0] + d, b[1] + d, b[2] - d, b[3] - d)


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


# --- Text metrics (estimates, see tactile_spec) ----------------------------------------


def braille_w(text: str, size: float = sp.BRAILLE_PT) -> float:
    """Ink width of `text` drawn as dots, first dot to last (`size` is kept for call compatibility
    and ignored). Same formula as brailleWidth in the frontend's tactileLayout.ts."""
    if not text:
        return 0.0
    return (len(text) - 1) * sp.BRAILLE_CELL_SPACING + sp.BRAILLE_DOT_SPACING + sp.BRAILLE_DOT_D


def print_w(text: str, size: float = sp.PRINT_PT) -> float:
    return len(text) * sp.PRINT_ADVANCE_EM * size


BR_ABOVE = sp.BRAILLE_INK_ABOVE
BR_BELOW = sp.BRAILLE_INK_BELOW
BR_H = BR_ABOVE + BR_BELOW


def braille_prim(text: str, x: float, baseline: float, owner: str | None, anchor: str = "start", role: str = "braille",
                 size: float = sp.BRAILLE_PT) -> Prim:
    w = braille_w(text, size)
    x0 = x if anchor == "start" else x - w if anchor == "end" else x - w / 2
    box = (x0, baseline - sp.BRAILLE_INK_ABOVE, x0 + w, baseline + sp.BRAILLE_INK_BELOW)
    return Prim("text", role, owner, box, text=text, size=size, family="dots", anchor=anchor,
                xy=(x, baseline), color=sp.COLOR_RAISED)


def print_prim(text: str, x: float, baseline: float, owner: str | None, anchor: str = "start",
               size: float = sp.PRINT_PT, leading: float = sp.PRINT_LEADING_PT) -> Prim:
    w = print_w(text, size)
    x0 = x if anchor == "start" else x - w if anchor == "end" else x - w / 2
    box = (x0, baseline - sp.PRINT_ASCENT_EM * size, x0 + w, baseline + sp.PRINT_DESCENT_EM * size)
    return Prim("text", "print", owner, box, text=text, size=size, family=sp.PRINT_FONT, anchor=anchor,
                xy=(x, baseline), leading=leading, color=sp.COLOR_PRINT)


def line_prim(role: str, owner: str | None, pts: list[tuple[float, float]], stroke_w: float = sp.WIRE_STROKE,
              dash: str | None = None) -> Prim:
    p = Prim("polyline" if len(pts) > 2 else "line", role, owner, stroke=sp.COLOR_RAISED, stroke_w=stroke_w, dash=dash,
             pts=pts)
    p.bbox = _union(p.segments())
    return p


# --- Rule checker ----------------------------------------------------------------------


def check_tactile(prims: list[Prim], spec=sp, *, is_key: bool = False) -> list[str]:
    """Violations of the style guide rules, each naming the rule. Empty list = compliant."""
    v: list[str] = []
    inch = lambda pt: f"{pt / spec.IN:.2f} in"  # noqa: E731

    def add(msg: str) -> None:
        if msg not in v:
            v.append(msg)

    # Colors
    for p in prims:
        for what, c in (("stroke", p.stroke), ("fill", p.fill)):
            if c not in spec.ALLOWED_COLORS:
                add(f"Colors: {p.role} {p.owner or ''} uses {what} {c}; only #000000 and #532e85 are allowed")
        if p.fill not in (spec.COLOR_RAISED, "none"):
            add(f"Colors: {p.role} {p.owner or ''} has fill {p.fill}; fills may only be black or none")
        if p.kind == "text":
            want = spec.COLOR_PRINT if p.role == "print" else spec.COLOR_RAISED
            if p.color != want:
                add(f"Colors: {p.role} text '{p.text}' is {p.color}, must be {want}")

    # Line weights
    expected = {"wire": spec.WIRE_STROKE, "terminal": spec.WIRE_STROKE, "bubble": spec.WIRE_STROKE,
                "gate": spec.IC_OUTLINE_STROKE, "leader": spec.LEADER_STROKE, "mark": spec.MARK_STROKE}
    for p in prims:
        if p.stroke != "none":
            if p.stroke_w not in spec.ALLOWED_STROKES:
                add(f"Line weights: {p.role} {p.owner or ''} is {p.stroke_w} pt; allowed 2, 4 or 8 pt")
            if p.role in expected and abs(p.stroke_w - expected[p.role]) > TOL:
                add(f"Line weights: {p.role} {p.owner or ''} is {p.stroke_w} pt, must be {expected[p.role]} pt")
            if p.role == "leader" and not p.dash:
                add(f"Style 1 Labeling: leader line for {p.owner} must be dotted")
            if p.role != "leader" and p.dash:
                add(f"Line weights: {p.role} {p.owner or ''} must be solid")
        if p.role in ("gate", "bubble") and p.fill != "none":
            add(f"Paper (hollow shapes): {p.role} {p.owner} must be hollow")
        if p.role == "leader" and len(p.pts) != 2:
            add(f"Style 1 Labeling: leader line for {p.owner} must be straight")

    # Fonts
    for p in prims:
        if p.kind != "text":
            continue
        if p.role in ("braille", "gate_type"):
            if any(not 0x2800 <= ord(ch) <= 0x283F for ch in p.text):
                add(f"Style 1 Labeling: braille '{p.text}' must be six-dot braille cells")
            if p.text != p.text.lower():
                add(f"Style 1 Labeling: braille '{p.text}' must be lowercase")
        else:
            if not spec.PRINT_MIN_PT - TOL <= p.size <= spec.PRINT_MAX_PT + TOL:
                add(f"Style 1 Labeling: print label '{p.text}' is {p.size} pt; must be {spec.PRINT_MIN_PT:g}-{spec.PRINT_MAX_PT:g} pt")
            if not spec.PRINT_LEADING_MIN_PT - TOL <= p.leading <= spec.PRINT_LEADING_MAX_PT + TOL:
                add(f"Style 1 Labeling: print label '{p.text}' leading {p.leading} pt; must be {spec.PRINT_LEADING_MIN_PT:g}-{spec.PRINT_LEADING_MAX_PT:g} pt")

    # Page margin (ours)
    m = spec.PAGE_MARGIN
    page: Box = (m - TOL, m - TOL, spec.PAGE_W - m + TOL, spec.PAGE_H - m + TOL)
    for p in prims:
        b = p.bbox
        if b[0] < page[0] or b[1] < page[1] or b[2] > page[2] or b[3] > page[3]:
            add(f"Medium (page margin {inch(m)}): {p.role} {p.owner or ''}{' ' + repr(p.text) if p.text else ''} reaches outside the printable area")

    # Orientation mark
    marks = sorted((p for p in prims if p.role == "mark"), key=lambda p: p.pts[0][1])
    ok = len(marks) == 3
    if ok:
        lens = [abs(p.pts[1][0] - p.pts[0][0]) for p in marks]
        ys = [p.pts[0][1] for p in marks]
        xc = [(p.pts[0][0] + p.pts[1][0]) / 2 for p in marks]
        ok = (
            all(abs(a - b) < 0.1 for a, b in zip(lens, spec.MARK_LENGTHS))
            and all(abs(ys[i + 1] - ys[i] - spec.MARK_LINE_GAP) < 0.1 for i in range(2))
            and all(abs(x) < 0.1 for x in xc)
            and all(abs(p.stroke_w - spec.MARK_STROKE) < TOL for p in marks)
            and all(abs(p.rotate - spec.MARK_ROTATION_DEG) < 0.1 for p in marks)
        )
    if not ok:
        add("Orientation: the triple-slash mark (4 pt; 0.35/0.7/1 in; 0.1 in apart; centred; 45 deg counter-clockwise) is missing or wrong")

    # Title
    if not any(p.role == "braille" and p.owner == "title" for p in prims) or not any(
        p.role == "print" and p.owner == "title" for p in prims
    ):
        add("Title: needs a braille title and a print title")

    # Junctions
    for p in prims:
        if p.role == "junction" and abs(p.shape[2] * 2 - spec.JUNCTION_SIZE) > 0.01:
            add(f"Connection points: junction dot must be {spec.JUNCTION_SIZE / spec.IN:.2f} in")

    # Components: spacing
    groups: dict[str, list[Box]] = {}
    for p in prims:
        if p.role in ("gate", "bubble", "terminal") and p.owner:
            groups.setdefault(p.owner, []).append(p.bbox)
    comps = {k: _union(b) for k, b in groups.items()}
    for (ka, a), (kb, b) in itertools.combinations(comps.items(), 2):
        d = _gap(a, b)
        if d < spec.BREATHING_ROOM - TOL:
            add(f"Style 3 breathing room: {ka} and {kb} are {inch(d)} apart (min {inch(spec.BREATHING_ROOM)})")

    # Gate braille padding
    gates = {p.owner: p for p in prims if p.role == "gate"}
    for p in prims:
        if p.role == "gate_type" and p.owner in gates:
            sx, sy, sw, sh = gates[p.owner].shape
            inner = (sx + spec.IC_OUTLINE_STROKE / 2, sy + spec.IC_OUTLINE_STROKE / 2,
                     sx + sw - spec.IC_OUTLINE_STROKE / 2, sy + sh - spec.IC_OUTLINE_STROKE / 2)
            pad = min(p.bbox[0] - inner[0], p.bbox[1] - inner[1], inner[2] - p.bbox[2], inner[3] - p.bbox[3])
            if pad < spec.GATE_PAD - TOL - 0.5:
                add(f"Style 3 breathing room: braille inside {p.owner} has {inch(pad)} padding (min {inch(spec.GATE_PAD)})")

    # Labels: distance to element (or leader), and overlaps
    leaders = {p.owner for p in prims if p.role == "leader"}
    labels = [p for p in prims if p.role in ("braille", "print")]
    for p in labels:
        if p.owner in comps:
            d = _gap(p.bbox, comps[p.owner])
            if p.role == "braille" and d > spec.LABEL_DISTANCE + spec.LABEL_DISTANCE_TOL and p.owner not in leaders:
                add(f"Style 1 Labeling: label '{p.text}' is {inch(d)} from {p.owner} (max {inch(spec.LABEL_DISTANCE)}) and has no leader line")
    for p in labels:
        if p.role == "print" and p.owner in comps:
            brs = [q for q in labels if q.role == "braille" and q.owner == p.owner]
            if brs and min(_gap(p.bbox, q.bbox) for q in brs) > 8.0:
                add(f"Style 1 Labeling: print label '{p.text}' must sit directly under or next to its braille")
    for p in labels:
        for q in prims:
            if q is p or (q.owner is not None and q.owner == p.owner) or q.role == "gate_type":
                continue
            boxes = q.segments() if q.kind in ("line", "polyline") and q.role != "mark" else [q.bbox]
            if any(_overlap(p.bbox, b) for b in boxes):
                add(f"Style 3 breathing room: label '{p.text}' overlaps {q.role} {q.owner or ''}{' ' + repr(q.text) if q.kind == 'text' else ''}")
    if not is_key:
        area = sum((p.bbox[2] - p.bbox[0]) * (p.bbox[3] - p.bbox[1]) for p in labels)
        if area / spec.PAGE_AREA > spec.LABEL_AREA_MAX_FRACTION:
            add(f"Workflow (key): labels take {area / spec.PAGE_AREA:.0%} of the page (max {spec.LABEL_AREA_MAX_FRACTION:.0%}); move labels to the key")

    # Wires: through components, and against each other
    wires = [p for p in prims if p.role == "wire"]
    for w in wires:
        for k, boxes in groups.items():
            # Each part on its own (box, bubble, terminal): the gap between a box and its bubble is open space.
            if any(_overlap(s, _shrink(box, 3.0)) for s in w.segments() for box in boxes):
                add(f"Style 3 breathing room: wire {w.owner} passes through {k}")
    for w1, w2 in itertools.combinations(wires, 2):
        if w1.owner == w2.owner:
            continue
        for (a0, a1), (b0, b1) in itertools.product(zip(w1.pts, w1.pts[1:]), zip(w2.pts, w2.pts[1:])):
            for axis in (0, 1):  # 0: vertical pieces (same x), 1: horizontal pieces (same y)
                o = 1 - axis
                if abs(a0[axis] - a1[axis]) < TOL and abs(b0[axis] - b1[axis]) < TOL:
                    d = abs(a0[axis] - b0[axis])
                    lo = max(min(a0[o], a1[o]), min(b0[o], b1[o]))
                    hi = min(max(a0[o], a1[o]), max(b0[o], b1[o]))
                    if hi - lo > 0.5 and d < spec.LANE_SPACING - TOL:
                        add(f"Style 3 breathing room: {w1.owner} and {w2.owner} run {inch(max(d - spec.WIRE_STROKE, 0))} apart (min {inch(spec.BREATHING_ROOM)})")
    return v


# --- Layout helpers --------------------------------------------------------------------


@dataclass
class Item:
    node: IRNode
    cy: float = 0.0
    w: float = 0.0  # drawn width (box + bubble for gates; terminal + label for io)
    h: float = 0.0  # height used for spacing
    above: float = 0.0  # extra clearance needed above (gate id label)
    n_pins: int = 0
    braille: str = ""
    type_braille: str = ""
    box_w: float = 0.0
    box_h: float = 0.0
    x0: float = 0.0  # left of the drawn extent
    in_x: float = 0.0
    out_x: float = 0.0
    n_out: int = 1
    outs: list[str] = field(default_factory=list)  # block outputs that are drawn (the ones the circuit uses)
    out_xs: list[float] = field(default_factory=list)  # x where each output pin's wire starts
    type_dy: float = 0.0  # braille name offset from the box centre (clear of a clock notch)

    @property
    def id(self) -> str:
        return self.node.id

    def pin_y(self, k: int) -> float:
        return self.cy + (k - (self.n_pins - 1) / 2) * sp.PIN_SPACING

    def out_pin_y(self, k: int) -> float:
        return self.cy + (k - (self.n_out - 1) / 2) * sp.PIN_SPACING

    def out_index(self, pin: str | None) -> int:
        if not self.outs:
            return 0
        pin = pin or self.node.out_pins[0]
        return self.outs.index(pin) if pin in self.outs else 0

    def start_x(self, k: int) -> float:
        return self.out_xs[k] if k < len(self.out_xs) else self.out_x


BUBBLE_R = sp.BUBBLE_DIAMETER / 2
LABEL_BLOCK_H = BR_H + 2 + sp.PRINT_PT  # braille ink + gap + print line
GATE_LABEL_ABOVE = sp.LABEL_DISTANCE + BR_H + sp.LABEL_DISTANCE  # label zone above a gate incl. clearances


def _make_items(ir: CircuitIR, notes: list[str]) -> list[Item]:
    pins: dict[str, int] = {}
    used: dict[str, set[str]] = {}
    for e in ir.edges:
        pins[e.target] = pins.get(e.target, 0) + 1
        used.setdefault(e.source, set()).add(e.source_pin or "")
    items = []
    for n in ir.nodes:
        it = Item(n)
        br, nt = to_braille_notes(n.label)
        notes.extend(nt)
        it.braille = br
        if n.role == "gate":
            block = blocks.is_block(n.gate_type or "")
            word = blocks.SPECS[n.gate_type].short if block else sp.GATE_BRAILLE[n.gate_type or "AND"]
            it.type_braille = to_braille_notes(word)[0]
            it.n_pins = max(len(n.in_pins) if block else pins.get(n.id, 1), 1)
            if block:
                # Only the outputs the circuit uses are drawn (an unused Q-bar is clutter to a finger);
                # the key still lists every output of the block.
                u = {p or n.out_pins[0] for p in used.get(n.id, set())}
                it.outs = [p for p in n.out_pins if p in u] or n.out_pins[:1]
            it.n_out = max(len(it.outs), 1)
            stroke = sp.IC_OUTLINE_STROKE
            it.box_w = max(sp.GATE_W_MIN, braille_w(it.type_braille) + 2 * (sp.GATE_PAD + stroke))
            need_h = max(sp.GATE_H_MIN, BR_H + 2 * (sp.GATE_PAD + stroke),
                         (max(it.n_pins, it.n_out) - 1) * sp.PIN_SPACING + 2 * (sp.PIN_END_MARGIN + stroke / 2))
            clk = [k for k, p in enumerate(n.in_pins) if p in blocks.CLOCK_PINS] if block else []
            if clk:
                # The braille name sits above (or below) the clock notch instead of beside it, so the
                # notch costs height, which the page has, rather than width, which it does not.
                ny = (clk[0] - (it.n_pins - 1) / 2) * sp.PIN_SPACING
                half = sp.CLOCK_NOTCH_H / 2
                if ny >= 0:
                    need_h = max(need_h, 2 * (BR_H + 2 * sp.GATE_PAD + stroke - (ny - half)))
                    top, bot = -need_h / 2 + stroke + sp.GATE_PAD, ny - half - sp.GATE_PAD
                else:
                    need_h = max(need_h, 2 * (BR_H + 2 * sp.GATE_PAD + stroke + (ny + half)))
                    top, bot = ny + half + sp.GATE_PAD, need_h / 2 - stroke - sp.GATE_PAD
                it.type_dy = (top + bot) / 2
            it.box_h = need_h
            inverted_out = n.gate_type in sp.INVERTING or "QN" in it.outs
            bub = sp.BUBBLE_DIAMETER if inverted_out else 0.0
            it.w = it.box_w + bub
            it.h = it.box_h
            it.above = GATE_LABEL_ABOVE
        else:
            lw = max(braille_w(br), print_w(n.label))
            it.w = sp.TERMINAL_LEN + sp.LABEL_DISTANCE + lw
            it.h = LABEL_BLOCK_H + 8
            it.n_pins = 1
        items.append(it)
    return items


def _pack(cols: dict[int, list[Item]], s: float) -> float:
    """Place item centres at -y*s, pushing items down where they would crowd. Returns the vertical extent."""
    top, bottom = float("inf"), float("-inf")
    for col in cols.values():
        prev: Item | None = None
        for it in sorted(col, key=lambda i: (-i.node.y, i.id)):
            cy = -it.node.y * s
            if prev is not None:
                extra = sp.BREATHING_ROOM + it.above if it.role == "gate" else 0.0
                cy = max(cy, prev.cy + (prev.h + it.h) / 2 + extra)
            it.cy = cy
            prev = it
            top = min(top, cy - it.h / 2 - it.above)
            bottom = max(bottom, cy + it.h / 2)
    return bottom - top


Item.role = property(lambda self: self.node.role)  # type: ignore[attr-defined]


@dataclass
class Lane:
    """One vertical wire run in a gap. Branches of the same signal that leave the same
    y share a lane: the signal comes in at y_in and leaves at each of y_outs."""

    gap: int
    y_in: float
    y_outs: list[float]
    net: str
    key: tuple
    x: float = 0.0

    @property
    def span(self) -> tuple[float, float]:
        ys = [self.y_in, *self.y_outs]
        return min(ys), max(ys)


@dataclass
class Route:
    edge_id: str
    net: str
    src: Item
    dst: Item
    pin: int
    ys: float
    yp: float
    out_k: int = 0  # which output of the source the wire leaves from
    feedback: bool = False
    ty: float | None = None  # track y when the wire needs one
    lane1: Lane | None = None  # first jog (after the source)
    lane2: Lane | None = None  # jog before the target


def _inside(y: float, ivs: list[tuple[float, float]]) -> bool:
    return any(a - 0.01 < y < b + 0.01 for a, b in ivs)


def _net(e) -> str:
    return f"{e.source}.{e.source_pin}" if e.source_pin else e.source


def _plan_routes(ir: CircuitIR, items: dict[str, Item], cols: dict[int, list[Item]], violations: list[str],
                 feedback_y: list[float]) -> list[Route]:
    """Wires left to right; feedback wires (into a state element from further right) loop under the circuit,
    each on its own track in `feedback_y`."""
    routes: list[Route] = []
    tracks: list[tuple[float, int, int, str]] = []
    order = sorted(ir.edges, key=lambda e: (items[e.target].node.level, items[e.target].cy, e.pin or 0))
    fb_k = 0
    for e in order:
        src, dst = items[e.source], items[e.target]
        ls, lt = src.node.level, dst.node.level
        pin = e.pin or 0
        k = src.out_index(e.source_pin)
        ys = src.out_pin_y(k) if src.node.role == "gate" else src.cy
        r = Route(e.id, _net(e), src, dst, pin, ys, dst.pin_y(pin) if dst.node.role == "gate" else dst.cy, k)
        if lt <= ls:
            r.feedback = True
            r.ty = feedback_y[fb_k] if fb_k < len(feedback_y) else feedback_y[-1]
            fb_k += 1
            routes.append(r)
            continue
        ivs = []
        for c in range(ls + 1, lt):
            for g in cols.get(c, []):
                ivs.append((g.cy - g.h / 2 - g.above - 4, g.cy + g.h / 2 + sp.BREATHING_ROOM))
        if lt - ls > 1 and _inside(r.ys, ivs):
            cands = []
            for a, b in ivs:
                cands += [a, b]
            cands.append(r.yp)
            best = None
            for ty in cands:
                if _inside(ty, ivs) and not any(abs(ty - a) < 0.02 or abs(ty - b) < 0.02 for a, b in ivs):
                    continue
                if _inside(ty, [(a + 0.02, b - 0.02) for a, b in ivs]):
                    continue
                if not sp.SCHEMATIC_TOP <= ty <= sp.SCHEMATIC_BOTTOM:
                    continue
                if any(n != r.net and abs(ty - t) < sp.LANE_SPACING - TOL and not (hi <= ls or lo >= lt)
                       for t, lo, hi, n in tracks):
                    continue
                cost = abs(ty - r.yp) + 0.2 * abs(ty - r.ys)
                if best is None or cost < best[0]:
                    best = (cost, ty)
            if best is None:
                violations.append(f"Style 3 breathing room: no clear path for the wire from {src.node.label} to {dst.node.label}")
                r.ty = r.ys
            else:
                r.ty = best[1]
                tracks.append((r.ty, ls, lt, r.net))
        routes.append(r)
    return routes


def _assign_lanes(routes: list[Route]) -> dict[int, list[Lane]]:
    gaps: dict[int, list[Lane]] = {}
    shared: dict[tuple, Lane] = {}

    def lane(gap: int, y_in: float, y_out: float, net: str, key: tuple) -> Lane:
        k = (gap, net, round(y_in, 1))
        ln = shared.get(k)
        if ln is None:
            ln = shared[k] = Lane(gap, y_in, [], net, key)
            gaps.setdefault(gap, []).append(ln)
        if all(abs(y_out - y) > TOL for y in ln.y_outs):
            ln.y_outs.append(y_out)
        return ln

    for r in routes:
        ls, lt = r.src.node.level, r.dst.node.level
        if r.ty is None:
            if abs(r.ys - r.yp) > TOL:
                r.lane2 = lane(lt - 1, r.ys, r.yp, r.net, (r.edge_id, 2))
        else:
            if abs(r.ys - r.ty) > TOL:
                r.lane1 = lane(ls, r.ys, r.ty, r.net, (r.edge_id, 1))
            if abs(r.ty - r.yp) > TOL:
                r.lane2 = lane(lt - 1, r.ty, r.yp, r.net, (r.edge_id, 2))
    return gaps


def _lane_cost(order: tuple[Lane, ...]) -> int:
    c = 0
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            if a.net == b.net:
                continue
            lo, hi = a.span
            if lo + TOL < b.y_in < hi - TOL:
                c += 1
            lo, hi = b.span
            c += sum(1 for y in a.y_outs if lo + TOL < y < hi - TOL)
            # a's outgoing runs and b's incoming run share the stretch between the two lanes:
            # closer than one lane spacing they would merge to the touch.
            c += sum(1 for y in a.y_outs if TOL < abs(y - b.y_in) < sp.LANE_SPACING - TOL)
    return c


def _order_lanes(lanes: list[Lane]) -> list[Lane]:
    base = sorted(lanes, key=lambda ln: (ln.y_in + sum(ln.y_outs) / len(ln.y_outs), ln.key))
    if len(lanes) > 7:
        return base
    best = min(itertools.permutations(base), key=_lane_cost)
    return list(best)


def _clean(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for p in pts:
        if out and abs(out[-1][0] - p[0]) < 0.01 and abs(out[-1][1] - p[1]) < 0.01:
            continue
        out.append(p)
    i = 1
    while i < len(out) - 1:
        a, b, c = out[i - 1], out[i], out[i + 1]
        if (abs(a[0] - b[0]) < 0.01 and abs(b[0] - c[0]) < 0.01) or (abs(a[1] - b[1]) < 0.01 and abs(b[1] - c[1]) < 0.01):
            del out[i]
        else:
            i += 1
    return out


# --- Title, orientation mark --------------------------------------------------------------


def _fit_words(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars].rsplit(" ", 1)[0] or text[:max_chars]
    return cut.rstrip(" ,;:-")


TITLE_MAX_W = sp.MARK_CENTER[0] - 36 - sp.LABEL_DISTANCE - sp.PAGE_MARGIN


def _title_prims(title: str, notes: list[str], extensions: list[str]) -> list[Prim]:
    br, nt = to_braille_notes(title)
    notes.extend(nt)
    fit = title
    while braille_w(to_braille_notes(fit)[0]) > TITLE_MAX_W or print_w(fit, sp.TITLE_PRINT_PT) > TITLE_MAX_W:
        shorter = _fit_words(fit, len(fit) - 1)
        if not shorter or shorter == fit:
            break
        fit = shorter
    if fit != title:
        extensions.append(f"Title shortened to fit on one line: '{fit}'")
        br = to_braille_notes(fit)[0]
    x = sp.PAGE_MARGIN
    base_b = sp.PAGE_MARGIN + BR_ABOVE
    base_p = base_b + BR_BELOW + 6 + sp.PRINT_ASCENT_EM * sp.TITLE_PRINT_PT
    return [braille_prim(br, x, base_b, "title"),
            print_prim(fit, x, base_p, "title", size=sp.TITLE_PRINT_PT, leading=sp.PRINT_LEADING_MAX_PT)]


def _mark_prims() -> list[Prim]:
    import math

    cx, cy = sp.MARK_CENTER
    out = []
    for dy, length in zip((-sp.MARK_LINE_GAP, 0.0, sp.MARK_LINE_GAP), sp.MARK_LENGTHS):
        p = Prim("line", "mark", "mark", stroke=sp.COLOR_RAISED, stroke_w=sp.MARK_STROKE,
                 pts=[(-length / 2, dy), (length / 2, dy)], rotate=sp.MARK_ROTATION_DEG)
        a = math.radians(sp.MARK_ROTATION_DEG)
        g = [(cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a)) for x, y in p.pts]
        h = sp.MARK_STROKE / 2
        p.bbox = (min(q[0] for q in g) - h, min(q[1] for q in g) - h, max(q[0] for q in g) + h, max(q[1] for q in g) + h)
        p.transform = f"translate({_fmt(cx)} {_fmt(cy)}) rotate({_fmt(sp.MARK_ROTATION_DEG)})"
        out.append(p)
    return out


# --- SVG writer ----------------------------------------------------------------------------


def _braille_dots(p: Prim) -> str:
    """One braille record as filled circles (dots 1-3 down the left column, 4-6 down the right).
    The cells start at the record's left edge; the lowest dots rest on its baseline."""
    r = sp.BRAILLE_DOT_D / 2
    top = p.xy[1] - sp.BRAILLE_CELL_H
    dots = []
    for i, ch in enumerate(p.text):
        bits = ord(ch) - 0x2800
        left = p.bbox[0] + i * sp.BRAILLE_CELL_SPACING
        for d in range(6):
            if bits & (1 << d):
                cx = left + r + (sp.BRAILLE_DOT_SPACING if d >= 3 else 0.0)
                cy = top + r + (d % 3) * sp.BRAILLE_DOT_SPACING
                dots.append(f'<circle cx="{_fmt(cx)}" cy="{_fmt(cy)}" r="{_fmt(r)}"/>')
    label = escape(p.text, {chr(34): "&quot;"})
    return f'<g fill="{p.color}" data-braille="{label}">{"".join(dots)}</g>'


def _svg(prims: list[Prim], title: str, desc: str) -> str:
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{sp.SVG_WIDTH}" height="{sp.SVG_HEIGHT}" '
        f'viewBox="{sp.SVG_VIEWBOX}" role="img" aria-label="{escape(title, {chr(34): "&quot;"})}">',
        f"<title>{escape(title)}</title>",
        f"<desc>{escape(desc)}</desc>",
    ]
    for p in prims:
        k = p.stroke
        if p.kind == "text" and p.role in ("braille", "gate_type"):
            out.append(_braille_dots(p))
            continue
        if p.kind == "text":
            anchor = f' text-anchor="{p.anchor}"' if p.anchor != "start" else ""
            out.append(f'<text x="{_fmt(p.xy[0])}" y="{_fmt(p.xy[1])}" font-family="{p.family}" font-size="{_fmt(p.size)}" '
                       f'fill="{p.color}"{anchor}>{escape(p.text)}</text>')
            continue
        common = f'fill="{p.fill}"'
        if k != "none":
            common += f' stroke="{k}" stroke-width="{_fmt(p.stroke_w)}"'
            if p.kind in ("line", "polyline"):
                common += ' stroke-linejoin="miter"'
            if p.dash:
                common += f' stroke-dasharray="{p.dash}"'
        if p.kind == "rect":
            x, y, w, h = p.shape
            out.append(f'<rect x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" height="{_fmt(h)}" {common}/>')
        elif p.kind == "circle":
            cx, cy, r = p.shape
            out.append(f'<circle cx="{_fmt(cx)}" cy="{_fmt(cy)}" r="{_fmt(r)}" {common}/>')
        elif p.role == "mark":
            (x1, y1), (x2, y2) = p.pts
            out.append(f'<line x1="{_fmt(x1)}" y1="{_fmt(y1)}" x2="{_fmt(x2)}" y2="{_fmt(y2)}" '
                       f'transform="{p.transform}" {common}/>')
        elif p.kind == "line":
            (x1, y1), (x2, y2) = p.pts
            out.append(f'<line x1="{_fmt(x1)}" y1="{_fmt(y1)}" x2="{_fmt(x2)}" y2="{_fmt(y2)}" {common}/>')
        else:
            pts = " ".join(f"{_fmt(x)},{_fmt(y)}" for x, y in p.pts)
            out.append(f'<polyline points="{pts}" {common}/>')
    out.append("</svg>")
    return "\n".join(out)


# --- Schematic -----------------------------------------------------------------------------


def _build_schematic(ir: CircuitIR, title: str, notes: list[str], extensions: list[str], violations: list[str],
                     labels_on: bool = True) -> list[Prim] | None:
    items_l = _make_items(ir, notes)
    items = {i.id: i for i in items_l}
    cols: dict[int, list[Item]] = {}
    for it in items_l:
        cols.setdefault(it.node.level, []).append(it)
    n_cols = max(cols) + 1
    n_fb = sum(1 for e in ir.edges if items[e.target].node.level <= items[e.source].node.level)
    reserve = (sp.BREATHING_ROOM + sp.LANE_SPACING * n_fb) if n_fb else 0.0
    avail_h = sp.SCHEMATIC_BOTTOM - sp.SCHEMATIC_TOP - reserve
    avail_w = sp.SCHEMATIC_RIGHT - sp.SCHEMATIC_LEFT

    # Largest vertical scale that still fits the page height (Workflow: scale to fit).
    y_range = max(i.node.y for i in items_l) - min(i.node.y for i in items_l)
    lo, hi = 0.0, avail_h / max(y_range, 0.01) * 2
    if _pack(cols, lo) > avail_h:
        need = _pack(cols, 0.0) / sp.IN
        violations.append(f"Medium (one graphic per 8.5 x 11 in page): circuit needs {need:.1f} in of height at minimum sizes, page has {avail_h / sp.IN:.1f} in")
        return None
    for _ in range(40):
        mid = (lo + hi) / 2
        if _pack(cols, mid) <= avail_h:
            lo = mid
        else:
            hi = mid
    extent = _pack(cols, lo)
    top = min(i.cy - i.h / 2 - i.above for i in items_l)
    shift = sp.SCHEMATIC_TOP + (avail_h - extent) / 2 - top
    for i in items_l:
        i.cy += shift
    lowest = max(i.cy + i.h / 2 for i in items_l)
    feedback_y = [lowest + sp.BREATHING_ROOM + sp.LANE_SPACING * (k + 0.5) for k in range(n_fb)]

    routes = _plan_routes(ir, items, cols, violations, feedback_y)
    gap_lanes = _assign_lanes(routes)
    for g in gap_lanes:
        gap_lanes[g] = _order_lanes(gap_lanes[g])

    # Horizontal layout: column widths and gaps wide enough for their lanes.
    col_w = {c: max(i.w for i in cols[c]) for c in cols}
    gap_min = {g: 2 * sp.LABEL_DISTANCE + max(len(gap_lanes.get(g, [])) - 1, 0) * sp.LANE_SPACING for g in range(n_cols - 1)}
    need_w = sum(col_w.values()) + sum(gap_min.values())
    if need_w > avail_w:
        violations.append(f"Medium (one graphic per 8.5 x 11 in page): circuit needs {need_w / sp.IN:.1f} in of width at minimum sizes, page has {avail_w / sp.IN:.1f} in")
        return None
    extra = min((avail_w - need_w) / max(n_cols - 1, 1), 2.0 * sp.IN)
    gap_w = {g: gap_min[g] + extra for g in gap_min}
    used = need_w + extra * (n_cols - 1)
    col_x: dict[int, float] = {}
    x = sp.SCHEMATIC_LEFT + (avail_w - used) / 2
    for c in range(n_cols):
        col_x[c] = x
        x += col_w[c] + gap_w.get(c, 0.0)

    for g, lanes in gap_lanes.items():
        left = col_x[g] + col_w[g] + sp.LABEL_DISTANCE
        right = col_x[g + 1] - sp.LABEL_DISTANCE
        block = (len(lanes) - 1) * sp.LANE_SPACING
        start = left + (right - left - block) / 2
        for k, ln in enumerate(lanes):
            ln.x = start + k * sp.LANE_SPACING

    prims: list[Prim] = []
    gate_labels: list[tuple[Item, Box]] = []
    lw = sp.WIRE_STROKE

    for c, col in cols.items():
        for it in col:
            n, cy = it.node, it.cy
            if n.role == "input":
                x1 = col_x[c] + col_w[c]
                x0 = x1 - sp.TERMINAL_LEN
                t = line_prim("terminal", it.id, [(x0, cy), (x1, cy)])
                prims.append(t)
                it.out_x = x1
                top_ = cy - LABEL_BLOCK_H / 2
                lx = x0 - sp.LABEL_DISTANCE
                prims.append(braille_prim(it.braille, lx, top_ + BR_ABOVE, it.id, "end"))
                prims.append(print_prim(n.label, lx, top_ + BR_H + 2 + sp.PRINT_ASCENT_EM * sp.PRINT_PT, it.id, "end"))
            elif n.role == "output":
                x0 = col_x[c]
                x1 = x0 + sp.TERMINAL_LEN
                prims.append(line_prim("terminal", it.id, [(x0, cy), (x1, cy)]))
                it.in_x = x0
                top_ = cy - LABEL_BLOCK_H / 2
                lx = x1 + sp.LABEL_DISTANCE
                prims.append(braille_prim(it.braille, lx, top_ + BR_ABOVE, it.id, "start"))
                prims.append(print_prim(n.label, lx, top_ + BR_H + 2 + sp.PRINT_ASCENT_EM * sp.PRINT_PT, it.id, "start"))
            else:
                bx0 = col_x[c] + (col_w[c] - it.w) / 2
                bx1 = bx0 + it.box_w
                by0, by1 = cy - it.box_h / 2, cy + it.box_h / 2
                st = sp.IC_OUTLINE_STROKE
                r = Prim("rect", "gate", it.id, (bx0, by0, bx1, by1), stroke=sp.COLOR_RAISED, stroke_w=st,
                         shape=(bx0 + st / 2, by0 + st / 2, it.box_w - st, it.box_h - st))
                prims.append(r)
                it.in_x = bx0
                it.out_x = bx1
                it.out_xs = [bx1] * it.n_out
                if n.gate_type in sp.INVERTING:
                    rr = BUBBLE_R - lw / 2
                    prims.append(Prim("circle", "bubble", it.id, (bx1, cy - BUBBLE_R, bx1 + 2 * BUBBLE_R, cy + BUBBLE_R),
                                      stroke=sp.COLOR_RAISED, stroke_w=lw, shape=(bx1 + BUBBLE_R, cy, rr)))
                    it.out_x = bx1 + 2 * BUBBLE_R
                    it.out_xs = [it.out_x]
                for k, pin in enumerate(it.outs):
                    if pin == "QN":
                        # Inverted output of a flip-flop or latch: the same hollow bubble as an inverting gate.
                        oy = it.out_pin_y(k)
                        rr = BUBBLE_R - lw / 2
                        prims.append(Prim("circle", "bubble", it.id, (bx1, oy - BUBBLE_R, bx1 + 2 * BUBBLE_R, oy + BUBBLE_R),
                                          stroke=sp.COLOR_RAISED, stroke_w=lw, shape=(bx1 + BUBBLE_R, oy, rr)))
                        it.out_xs[k] = bx1 + 2 * BUBBLE_R
                for k, pin in enumerate(n.in_pins):
                    if pin in blocks.CLOCK_PINS:
                        # Clock input: a raised hollow triangle (notch) just inside the box at the pin.
                        py = it.pin_y(k)
                        st_in = bx0 + sp.IC_OUTLINE_STROKE
                        hw = sp.CLOCK_NOTCH_H / 2
                        tri = [(st_in, py - hw), (st_in + sp.CLOCK_NOTCH_W, py), (st_in, py + hw)]
                        prims.append(line_prim("clock", it.id, tri))
                tx = (bx0 + bx1) / 2
                base = cy + it.type_dy + (BR_ABOVE - BR_BELOW) / 2
                prims.append(braille_prim(it.type_braille, tx, base, it.id, "middle", role="gate_type"))
                gate_labels.append((it, (bx0, by0, bx1, by1)))

    # Wires
    wire_prims: list[Prim] = []
    net_routes: dict[str, list[Route]] = {}
    for r in routes:
        sx = r.src.start_x(r.out_k)
        px = r.dst.in_x
        pts = [(sx, r.ys)]
        if r.ty is None:
            if r.lane2:
                pts += [(r.lane2.x, r.ys), (r.lane2.x, r.yp)]
        else:
            if r.lane1:
                pts += [(r.lane1.x, r.ys), (r.lane1.x, r.ty)]
            else:
                pts += [(sx, r.ty)]
            if r.lane2:
                pts += [(r.lane2.x, r.ty), (r.lane2.x, r.yp)]
        pts.append((px, r.yp))
        wire_prims.append(line_prim("wire", f"net:{r.net}", _clean(pts)))
        net_routes.setdefault(r.net, []).append(r)
    prims += wire_prims

    # Junction dots where a signal fans out: any point where three or more wire pieces of one signal meet
    for net, rs in net_routes.items():
        if len(rs) < 2:
            continue
        segs = []
        for w in wire_prims:
            if w.owner == f"net:{net}":
                segs += list(zip(w.pts, w.pts[1:]))
        verts = {(round(x, 1), round(y, 1)) for sg in segs for x, y in sg}
        for vx, vy in sorted(verts):
            dirs = set()
            for (ax, ay), (bx, by) in segs:
                if abs(ay - by) < TOL and abs(ay - vy) < 0.15 and min(ax, bx) - 0.15 <= vx <= max(ax, bx) + 0.15:
                    if max(ax, bx) > vx + 0.15:
                        dirs.add("E")
                    if min(ax, bx) < vx - 0.15:
                        dirs.add("W")
                if abs(ax - bx) < TOL and abs(ax - vx) < 0.15 and min(ay, by) - 0.15 <= vy <= max(ay, by) + 0.15:
                    if max(ay, by) > vy + 0.15:
                        dirs.add("S")
                    if min(ay, by) < vy - 0.15:
                        dirs.add("N")
            if len(dirs) >= 3:
                d = sp.JUNCTION_SIZE
                prims.append(Prim("circle", "junction", f"net:{net}", (vx - d / 2, vy - d / 2, vx + d / 2, vy + d / 2),
                                  stroke="none", fill=sp.COLOR_RAISED, shape=(vx, vy, d / 2)))

    # Gate id labels, 0.25 in above each gate (below, or on a leader line, if that spot is taken)
    if labels_on:
        for it, box in gate_labels:
            _place_gate_label(prims, it, box)
    return prims


def _hits(prims: list[Prim], box: Box, ignore: set[str]) -> bool:
    for p in prims:
        if p.owner in ignore:
            continue
        boxes = p.segments() if p.kind in ("line", "polyline") else [p.bbox]
        if any(_overlap(box, b) for b in boxes):
            return True
    return False


def _place_gate_label(prims: list[Prim], it: Item, box: Box) -> None:
    n = it.node
    br = it.braille
    pr = n.label
    gap = 6.0
    wb, wp = braille_w(br), print_w(pr)
    total = wb + gap + wp
    cx = (box[0] + box[2]) / 2
    x0 = cx - total / 2
    d = sp.LABEL_DISTANCE
    # candidates: (direction, extra distance) ; extra > 0 means a leader line is needed
    for direction, extra in ((-1, 0.0), (1, 0.0), (-1, 36.0), (1, 36.0), (-1, 72.0), (1, 72.0)):
        dist = d + extra
        if direction < 0:
            base = box[1] - dist - BR_BELOW
        else:
            base = box[3] + dist + BR_ABOVE
        b = braille_prim(br, x0, base, n.id)
        p = print_prim(pr, x0 + wb + gap, base, n.id)
        region = _union([b.bbox, p.bbox])
        leader = None
        if extra:
            edge_y = box[1] if direction < 0 else box[3]
            near_y = region[3] if direction < 0 else region[1]
            leader = line_prim("leader", n.id, [(cx, near_y), (cx, edge_y)], sp.LEADER_STROKE, sp.LEADER_DASH)
            # keep the leader off the label text itself
        probe = [region] + ([leader.bbox] if leader else [])
        if any(_hits(prims, bx, {n.id}) for bx in probe):
            continue
        if region[0] < sp.PAGE_MARGIN or region[2] > sp.PAGE_W - sp.PAGE_MARGIN or region[1] < sp.SCHEMATIC_TOP - 40 \
                or region[3] > sp.PAGE_H - sp.PAGE_MARGIN:
            continue
        prims += [b, p] + ([leader] if leader else [])
        return
    # nothing worked: place at the preferred spot anyway; the checker will report it
    base = box[1] - d - BR_BELOW
    prims += [braille_prim(br, x0, base, n.id), print_prim(pr, x0 + wb + gap, base, n.id)]


# --- Key page -------------------------------------------------------------------------------


def _wrap(text: str, max_chars: int) -> list[str]:
    # Braille uses the blank cell U+2800 between words; print uses a space.
    sep = "\u2800" if "\u2800" in text and " " not in text else " "
    words, lines, cur = text.split(sep), [], ""
    for w in words:
        if not w:
            continue
        if cur and len(cur) + 1 + len(w) > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur}{sep}{w}" if cur else w
    return lines + ([cur] if cur else [])


KEY_BRAILLE_PITCH = BR_H + 8.0


def _key_rows(ir: CircuitIR, logic: LogicAnalysis) -> list[tuple[str, str]]:
    """The key page's rows as (braille source, print text): inputs, parts, outputs, next states."""
    names = {n.id: n.label for n in ir.nodes}
    ins: dict[str, list[str]] = {}
    for e in sorted(ir.edges, key=lambda e: (e.target, e.pin or 0)):
        ins.setdefault(e.target, []).append(e.source)
    exprs = {o.name: o.text for o in logic.expressions}
    rows: list[tuple[str, str]] = []
    for n in ir.nodes:
        if n.role == "input":
            rows.append((f"input {n.label}", f"Input {n.label}"))
    src_of: dict[str, list[str]] = {}
    for e in sorted(ir.edges, key=lambda e: (e.target, e.pin or 0)):
        src_of.setdefault(e.target, []).append(names[e.source] + (f" {e.source_pin.lower()}" if e.source_pin else ""))
    for n in sorted((n for n in ir.nodes if n.role == "gate"), key=lambda n: (n.level, -n.y, n.id)):
        srcs = src_of.get(n.id, [])
        if n.in_pins:
            pins_br = ", ".join(f"{p.lower()} {s}" for p, s in zip(n.in_pins, srcs))
            pins_pr = ", ".join(f"{p} from {s}" for p, s in zip(n.in_pins, srcs))
            u = {e.source_pin or n.out_pins[0] for e in ir.edges if e.source == n.id}
            drawn = [p for p in n.out_pins if p in u] or n.out_pins[:1]
            outs = ", ".join(drawn)
            unused = [p for p in n.out_pins if p not in drawn]
            extra = f" Not drawn (unused): {', '.join(unused)}." if unused else ""
            rows.append((f"{n.label} {n.type_name}: {pins_br}; out {outs.lower()}",
                         f"{n.label}: {n.type_name}. Pins top to bottom: {pins_pr}. Outputs top to bottom: {outs}.{extra}"))
        else:
            rows.append((f"{n.label} {n.gate_type} {' '.join(srcs)}", f"{n.label}: {n.gate_type} of {', '.join(srcs)}"))
    for n in ir.nodes:
        if n.role == "output":
            src = [names[s] for s in ins.get(n.id, [])]
            if n.label in exprs:
                rows.append((f"{n.label} = {exprs[n.label]}", f"{n.label} = {exprs[n.label]}"))
            else:
                rows.append((f"output {n.label} from {' '.join(src)}", f"Output {n.label} from {', '.join(src)}"))
    for e in logic.next_state:
        rows.append((f"next {e.name[:-1]} = {e.text}", f"Next {e.name[:-1]} (after the clock) = {e.text}"))
    return rows


def _build_key(ir: CircuitIR, logic: LogicAnalysis, title: str, notes: list[str], extensions: list[str],
               overflow: list[str]) -> list[Prim]:
    prims = _title_prims(f"key: {title}", notes, extensions) + _mark_prims()
    rows = _key_rows(ir, logic)
    x0, x1 = sp.PAGE_MARGIN, sp.PAGE_W - sp.PAGE_MARGIN
    width = x1 - x0
    y = sp.SCHEMATIC_TOP
    for br_src, pr_src in rows:
        br, nt = to_braille_notes(br_src.lower())
        notes.extend(nt)
        side = braille_w(br) + sp.LABEL_DISTANCE + print_w(pr_src) <= width
        if side:
            base = y + BR_ABOVE
            prims.append(braille_prim(br, x0, base, f"key:{br_src}"))
            prims.append(print_prim(pr_src, x0 + braille_w(br) + sp.LABEL_DISTANCE, base, f"key:{br_src}"))
            y += BR_H + sp.KEY_ROW_GAP
        else:
            for line in _wrap(br, max(1, int((width - braille_w("⠁")) // sp.BRAILLE_CELL_SPACING) + 1)):
                prims.append(braille_prim(line, x0, y + BR_ABOVE, f"key:{br_src}"))
                y += KEY_BRAILLE_PITCH
            for line in _wrap(pr_src, int(width // print_w("x"))):
                prims.append(print_prim(line, x0, y + sp.PRINT_ASCENT_EM * sp.PRINT_PT, f"key:{br_src}"))
                y += sp.PRINT_LEADING_PT
            y += sp.KEY_ROW_GAP
    if y - sp.KEY_ROW_GAP > sp.PAGE_H - sp.PAGE_MARGIN:
        overflow.append(f"Key page: the key needs {(y - sp.KEY_ROW_GAP) / sp.IN:.1f} in of height and overflows the page; reduce the circuit or split the key")
    return prims


# --- Entry point ---------------------------------------------------------------------------


def generate_tactile(ir: CircuitIR, logic: LogicAnalysis) -> TactileResult:
    """Never raises: any unexpected error is logged and becomes a blocked result with a fixed
    explanation (violations are shown to the person, so no exception text goes in them)."""
    try:
        return _generate(ir, logic)
    except Exception:  # noqa: BLE001
        log.exception("tactile generation failed")
        return TactileResult(schematic_svg=None, key_svg=None,
                             violations=["The tactile graphic could not be generated for this circuit."], extensions=[])


def _generate(ir: CircuitIR, logic: LogicAnalysis) -> TactileResult:
    title = ir.title or sp.DEFAULT_TITLE
    notes: list[str] = []
    extensions = [
        "Logic gates are not in the guide: each is a hollow rectangle with an 8 pt outline (the IC outline weight; thickness marks a component versus 2 pt wires) with its type in braille inside.",
        f"Gate box is at least 1.0 x 0.75 in and widens so the braille keeps 0.25 in clear of the inner edge of the outline; each braille cell takes 6.2 mm and is 6.5 mm tall.",
        "Inverting gates (NOT, NAND, NOR, XNOR) have a hollow 0.25 in output bubble (2 pt line) touching the box edge; the 6 mm subelement gap is not applied between bubble and box because they must touch to read as one symbol.",
        "Gate input pins are 2 pt wire ends, 0.25 in apart edge to edge; wires are orthogonal with one vertical lane per wire, lanes 0.25 in apart, and long wires route around gates in the columns they pass.",
        "Gate ids (braille, with print beside it) sit 0.25 in above each gate; they move below it or onto a dotted leader line if the spot is taken, and are dropped to the key if labels exceed 20% of the page.",
        "Input and output terminals are 0.5 in lines with the braille name 0.25 in from the line end and the print name under it.",
        "A key page is always produced (the guide asks for one with more than 3 labels), listing inputs, gates and output expressions.",
        "Braille is Grade 1 with a number sign before digits and no capital signs: signal names are treated as lowercase. Braille is drawn as dots (1.5 mm dots, 2.5 mm apart, 6.2 mm cell to cell, as in NLS Specification 800) instead of in the Apple Braille font, so the output does not depend on fonts installed on the server or the printer.",
        "Wires of different signals may cross without a dot; a 0.14 in filled dot marks only where a signal fans out.",
    ]
    if any(n.in_pins for n in ir.nodes):
        extensions += [
            "Blocks (multiplexers, decoders, adders, flip-flops, latches, registers, counters, shift registers) are not in the guide. Following its IC rule, each is a hollow rectangle with an 8 pt outline and a short braille name inside (mux, dec, fa, dff, jkff, reg, cnt, shr...).",
            "Block pins are spaced like gate pins, 0.25 in apart edge to edge, inputs on the left and outputs on the right, top to bottom in the order the key lists them; pin names go on the key page instead of the drawing so the symbol stays uncluttered. Only the outputs the circuit uses are drawn (an unused Q-bar is left off); the key names the rest.",
            "The braille name inside a block with a clock sits above or below the clock notch, 0.25 in clear of it, so the notch costs height rather than width.",
            f"A clock input is marked with a raised hollow triangle ({sp.CLOCK_NOTCH_W / sp.IN:.2f} x {sp.CLOCK_NOTCH_H / sp.IN:.2f} in, 2 pt line) just inside the box at its pin, the usual clock symbol made tactile; an inverted output (Q-bar) has the same hollow bubble as an inverting gate.",
        ]
    if any(e.feedback for e in ir.edges):
        extensions.append("Feedback wires (from a later part back into a flip-flop, latch or register) leave to the right of their source and run back along their own track below the circuit, 0.25 in apart, so they never cross through a component.")
    violations: list[str] = []
    drawing = None
    for labels_on in (True, False):
        trial: list[str] = []
        prims = _build_schematic(ir, title, notes, extensions, trial, labels_on)
        if prims is None:
            violations = trial
            if labels_on:
                # Gate ids beside the parts may be what does not fit: try again with them on the key.
                extensions.append("The circuit only fits the page without gate ids beside the parts, so they were moved to the key.")
                continue
            break
        prims = _title_prims(title, notes, extensions) + _mark_prims() + prims
        found = trial + check_tactile(prims)
        label_area = [m for m in found if m.startswith("Workflow (key)")]
        if label_area and labels_on:
            extensions.append("Labels would take over 20% of the page, so gate ids were moved to the key.")
            continue
        violations, drawing = found, prims
        break
    if notes:
        extensions.extend(dict.fromkeys(notes))
    key_text = [pr for _, pr in _key_rows(ir, logic)]
    if drawing is None or violations:
        return TactileResult(schematic_svg=None, key_svg=None, violations=violations or ["Tactile graphic blocked."],
                             extensions=extensions, key=key_text)

    overflow: list[str] = []
    kp = _build_key(ir, logic, title, notes, extensions, overflow)
    key_viol = overflow + [f"Key page: {m}" for m in check_tactile(kp, is_key=True)]
    desc = "Tactile schematic for Swell Touch Paper: 11 x 8.5 in landscape. Black raised lines and braille; print labels in purple stay flat."
    return TactileResult(
        schematic_svg=_svg(drawing, title, desc),
        key_svg=_svg(kp, f"key: {title}", "Key page facing the tactile schematic."),
        violations=key_viol,
        extensions=extensions,
        key=key_text,
    )
