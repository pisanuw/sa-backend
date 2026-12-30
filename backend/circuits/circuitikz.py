"""Deterministic netlist -> CircuiTikZ.

The model never writes LaTeX: it only reads the image into a netlist, and this
module emits code that compiles every time, using the shared grid placement in
`layout.py`. Every wire turns vertical at its own x position just before its
gate, so no two vertical segments overlap. Junction dots mark the points where
a signal splits.
"""

from collections import defaultdict
from dataclasses import dataclass

from backend.circuits import blocks
from backend.circuits.graph import feedback_edges, signal_fanout
from backend.circuits.layout import PIN_GAP, layout_netlist
from backend.circuits.texutil import escape_text, math_name
from backend.circuits.schemas import LatexResult, Netlist

PORT = {
    "AND": "and port",
    "OR": "or port",
    "NOT": "not port",
    "BUF": "buffer port",
    "NAND": "nand port",
    "NOR": "nor port",
    "XOR": "xor port",
    "XNOR": "xnor port",
}
SINGLE_INPUT = {"NOT", "BUF"}

FIRST_BEND = 0.35
BLOCK_W = 1.8  # blocks are drawn as labelled rectangles this wide (cm)
BLOCK_PIN = 0.5  # pin spacing on a block
FEEDBACK_GAP = 0.45  # feedback wires run below the circuit, this far apart

DOCUMENT_TEMPLATE = r"""\documentclass[border=8pt]{standalone}
\usepackage{circuitikz}
\usetikzlibrary{calc}

\begin{document}
%s
\end{document}
"""


@dataclass
class _Branch:
    source: str
    level: float  # column of the destination; outputs use infinity
    offset: float
    bend: str | None  # name of the bend coordinate, None for outputs


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != 0 else "0"


# Measured CircuiTikZ port extents (cm) relative to the node position: two-input
# style ports reach 1.39 left and 0.15 right, NOT/BUF 0.7 each way; all about 0.56 up and down.
PORT_LEFT, PORT_RIGHT, PORT_HALF_H = 1.4, 0.2, 0.6
SMALL_PORT = 0.7
ID_LABEL_H = 0.4  # gate id printed above each part
OUT_SPACING = 0.8  # output terminals at least this far apart
CLEAR = 0.15  # a wire this close to a part counts as touching it


def _extent(gate, x: float, y: float) -> tuple[float, float, float, float]:
    """Box a part covers on the page: (x0, x1, y0, y1), its id label included."""
    if blocks.is_block(gate.type):
        rows = max(len(blocks.pin_names(gate)), len(blocks.output_pins(gate)), 2)
        hh = (rows * BLOCK_PIN + 0.4) / 2
        return x - BLOCK_W / 2, x + BLOCK_W / 2, y - hh, y + hh + ID_LABEL_H
    if gate.type in SINGLE_INPUT:
        return x - SMALL_PORT, x + SMALL_PORT, y - SMALL_PORT, y + SMALL_PORT + ID_LABEL_H
    return x - PORT_LEFT, x + PORT_RIGHT, y - PORT_HALF_H, y + PORT_HALF_H + ID_LABEL_H


def generate_circuitikz(netlist: Netlist) -> LatexResult:
    layout = layout_netlist(netlist)
    levels, columns, y = layout.levels, layout.columns, layout.y
    gates = {g.id: g for g in netlist.gates}
    name = {s: f"in{i}" for i, s in enumerate(netlist.inputs)} | {g.id: f"g{i}" for i, g in enumerate(netlist.gates)}
    fb = feedback_edges(netlist)
    max_level = layout.max_level

    def anchor(signal: str) -> str:
        b, pin = blocks.split(signal)
        if b not in gates:
            return name[signal]
        g = gates[b]
        if not blocks.is_block(g.type):
            return f"{name[b]}.out"
        outs = blocks.output_pins(g)
        return f"{name[b]}-o{outs.index(pin) if pin else 0}"

    def anchor_y(signal: str) -> float:
        b, pin = blocks.split(signal)
        if b not in gates or not blocks.is_block(gates[b].type):
            return y[b]
        outs = blocks.output_pins(gates[b])
        k = outs.index(pin) if pin else 0
        return y[b] + ((len(outs) - 1) / 2 - k) * BLOCK_PIN

    def level_of(signal: str) -> int:
        return levels.get(blocks.split(signal)[0], 0)

    def pin_anchor(gate, j: int) -> str:
        n = name[gate.id]
        if blocks.is_block(gate.type):
            return f"{n}-i{j - 1}"
        return f"{n}.in" if gate.type in SINGLE_INPUT else f"{n}.in {j}"

    # --- Plan the wires on the layout's columns, then widen the gaps that need room for them.
    x = dict(layout.x)
    box = {g.id: _extent(g, x[levels[g.id]], y[g.id]) for g in netlist.gates}

    def blocked(yv: float, x0: float, x1: float, skip: set[str]) -> bool:
        """Would a horizontal wire at yv from x0 to x1 run through a part?"""
        return any(
            gid not in skip and bx1 > x0 + 0.05 and bx0 < x1 - 0.05 and by0 - CLEAR < yv < by1 + CLEAR
            for gid, (bx0, bx1, by0, by1) in box.items()
        )

    def right_of(level: int) -> float:
        return max((box[g.id][1] for g in columns.get(level, [])), default=x[level])

    stubs: dict[int, int] = defaultdict(int)  # source column -> wires that turn in the gap right after it

    def take_stub(signal: str) -> tuple[int, int]:
        lv = level_of(signal)
        stubs[lv] += 1
        return lv, stubs[lv] - 1

    # Long wires whose straight run would cross a part leave the source, turn onto a track just
    # above or below the parts in the way, and turn again in the gap before their target.
    used: list[tuple[float, float, float]] = []  # (y, x0, x1) of tracks taken
    top_y = max((b[3] for b in box.values()), default=0.0) + 0.5

    def find_track(x0: float, x1: float, y_from: float, y_to: float, skip: set[str]) -> float:
        cands = [y_to, y_from]
        for gid, (bx0, bx1, by0, by1) in box.items():
            if gid not in skip and bx1 > x0 and bx0 < x1:
                cands += [by1 + CLEAR + 0.2, by0 - CLEAR - 0.2]
        best = None
        for ty in cands:
            if blocked(ty, x0, x1, skip):
                continue
            if any(abs(ty - t) < PIN_GAP and a < x1 and b > x0 for t, a, b in used):
                continue
            cost = abs(ty - y_to) + 0.3 * abs(ty - y_from)
            if best is None or cost < best[0]:
                best = (cost, ty)
        ty = best[1] if best else top_y + sum(1 for t, _, _ in used if t >= top_y) * FEEDBACK_GAP
        used.append((ty, x0, x1))
        return ty

    track_in: dict[tuple[str, int], tuple[int, int, float]] = {}  # (gate, pin) -> (column, stub, track y)
    for level in sorted(columns):
        for gate in columns[level]:
            for j, src in enumerate(gate.inputs, start=1):
                if (gate.id, j - 1) in fb or level_of(src) >= level - 1 and src not in netlist.inputs:
                    continue
                skip = {blocks.split(src)[0], gate.id}
                x0 = right_of(level_of(src)) if src not in netlist.inputs else 0.0
                if blocked(anchor_y(src), x0, box[gate.id][0], skip):
                    lv, k = take_stub(src)
                    pin_y = y[gate.id] + (((len(gate.inputs) - 1) / 2 - (j - 1)) * (BLOCK_PIN if blocks.is_block(gate.type) else 0.3))
                    ty = find_track(x0 + 0.3, box[gate.id][0], anchor_y(src), pin_y, skip)
                    track_in[(gate.id, j)] = (lv, k, ty)

    # Output terminals: at their source's height when that is free, otherwise spread at least
    # OUT_SPACING apart; a wire that would cross a part on the way takes a track too.
    x_end = x[max_level]
    desired = sorted(netlist.outputs, key=lambda o: -anchor_y(o.source))
    out_y: dict[str, float] = {}
    prev = None
    for o in desired:
        v = anchor_y(o.source)
        if prev is not None:
            v = min(v, prev - OUT_SPACING)
        out_y[o.name] = prev = v
    out_route: dict[str, tuple] = {}
    n_drops = 0
    for o in netlist.outputs:
        b = blocks.split(o.source)[0]
        src_lv = level_of(o.source)
        x0 = right_of(src_lv) if o.source not in netlist.inputs else 0.0
        ay, oy = anchor_y(o.source), out_y[o.name]
        if abs(ay - oy) < 1e-6 and not blocked(ay, x0, x_end + 1.0, {b}):
            out_route[o.name] = ("straight",)
        elif not blocked(oy, x0 + 0.3, x_end + 1.0, {b}) and not blocked(ay, x0, x0 + 0.3, {b}):
            out_route[o.name] = ("jog",) + take_stub(o.source)
        else:
            ty = find_track(x0 + 0.3, x_end + 1.0, ay, oy, {b})
            out_route[o.name] = ("track",) + take_stub(o.source) + (ty, n_drops)
            n_drops += 1

    # Widen: every column moves right by the stubs in the gaps before it.
    shift = 0.0
    for level in range(0, max_level + 1):
        x[level] = layout.x[level] + shift
        shift += stubs.get(level, 0) * PIN_GAP
    box = {g.id: _extent(g, x[levels[g.id]], y[g.id]) for g in netlist.gates}
    last_right = right_of(max_level)
    x_out = max(layout.x_out + shift, last_right + 0.6 + (stubs.get(max_level, 0) + n_drops) * PIN_GAP + 0.6)
    def stub_x(lv: int, k: int) -> float:
        return (right_of(lv) if lv else 0.0) + 0.3 + k * PIN_GAP

    lines: list[str] = []
    title = f": {escape_text(netlist.title)}" if netlist.title else ""
    lines.append(f"% Logic circuit{title}")
    lines.append(f"% Inputs: {', '.join(netlist.inputs)}")
    for gate in netlist.gates:
        if blocks.is_block(gate.type):
            pins = ", ".join(f"{p}={s}" for p, s in zip(blocks.pin_names(gate), gate.inputs))
            lines.append(f"% {gate.id}: {blocks.sized_name(gate)}, {pins}; outputs {', '.join(blocks.output_pins(gate))}")
        else:
            lines.append(f"% {gate.id}: {gate.type} gate, inputs {', '.join(gate.inputs)}")
    for out in netlist.outputs:
        lines.append(f"% Output {out.name} <- {out.source}")
    lines.append(r"\begin{circuitikz}")

    lines.append("  % Circuit inputs")
    for s in netlist.inputs:
        lines.append(
            rf"  \draw (0,{_fmt(y[s])}) coordinate ({name[s]}) node[ocirc] {{}} node[left=2pt] {{${math_name(s)}$}};"
        )

    lines.append("  % Gates and blocks")
    for gate in netlist.gates:
        if blocks.is_block(gate.type):
            lines.extend(_block_lines(gate, name[gate.id], x[levels[gate.id]], y[gate.id]))
            continue
        options = PORT[gate.type]
        if gate.type not in SINGLE_INPUT and len(gate.inputs) > 2:
            options += f", number inputs={len(gate.inputs)}"
        n = name[gate.id]
        lines.append(rf"  \node[{options}] ({n}) at ({_fmt(x[levels[gate.id]])},{_fmt(y[gate.id])}) {{}};")
        lines.append(rf"  \node[above, font=\scriptsize] at ({n}.north) {{{escape_text(gate.id)}}};")

    lines.append("  % Wires")
    branches: dict[str, list[_Branch]] = defaultdict(list)
    bottom = min(y.values(), default=0.0) - 1.4 - max((len(g.inputs) for g in netlist.gates), default=1) * BLOCK_PIN / 2
    n_fb = 0

    def via_track(src: str, lv: int, k: int, ty: float, tag: str) -> tuple[str, str]:
        """Coordinates for a wire that turns onto the track at height ty: returns (stub, track) names."""
        sx = stub_x(lv, k)
        stub, track = f"{tag}s", f"{tag}t"
        lines.append(rf"  \coordinate ({stub}) at ({_fmt(sx)},{_fmt(anchor_y(src))});")
        lines.append(rf"  \coordinate ({track}) at ({_fmt(sx)},{_fmt(ty)});")
        branches[src].append(_Branch(src, -1.0, -sx, stub))
        return stub, track

    for level in sorted(columns):
        k = 0
        for gate in columns[level]:
            n = name[gate.id]
            for j, src in enumerate(gate.inputs, start=1):
                pin = pin_anchor(gate, j)
                offset = FIRST_BEND + PIN_GAP * k
                bend = f"{n}-b{j}"
                lines.append(rf"  \coordinate ({bend}) at ($({pin})+(-{_fmt(offset)},0)$);")
                if (gate.id, j - 1) in fb:
                    # Feedback: out to the right of the source, down below the circuit, back left, up to the pin.
                    track = f"fb{n_fb}"
                    lines.append(rf"  \coordinate ({track}) at (0,{_fmt(bottom - n_fb * FEEDBACK_GAP)});")
                    lines.append(rf"  \coordinate ({track}r) at ($({anchor(src)})+({_fmt(0.4 + n_fb * PIN_GAP)},0)$);")
                    lines.append(rf"  \draw ({anchor(src)}) -- ({track}r) -- ({track}r |- {track}) -- ({bend} |- {track}) -- ({bend}) -- ({pin});")
                    n_fb += 1
                elif (gate.id, j) in track_in:
                    lv, sk, t = track_in[(gate.id, j)]
                    stub, track = via_track(src, lv, sk, t, f"{n}-t{j}")
                    lines.append(rf"  \draw ({anchor(src)}) -- ({stub}) -- ({track}) -- ({bend} |- {track}) -- ({bend}) -- ({pin});")
                else:
                    lines.append(rf"  \draw ({anchor(src)}) -| ({bend}) -- ({pin});")
                    branches[src].append(_Branch(src, level, offset, bend))
                k += 1

    lines.append("  % Outputs")
    lines.append(rf"  \coordinate (xout) at ({_fmt(x_out)},0);")
    for i, out in enumerate(netlist.outputs):
        a = anchor(out.source)
        term = rf"node[ocirc] {{}} node[right=2pt] {{${math_name(out.name)}$}}"
        route = out_route[out.name]
        if route[0] == "straight":
            lines.append(rf"  \draw ({a}) -- ({a} -| xout) {term};")
            branches[out.source].append(_Branch(out.source, float("inf"), 0.0, None))
            continue
        tip = f"out{i}"
        lines.append(rf"  \coordinate ({tip}) at ({_fmt(x_out)},{_fmt(out_y[out.name])});")
        if route[0] == "jog":
            _, lv, sk = route
            sx = stub_x(lv, sk)
            stub = f"out{i}s"
            lines.append(rf"  \coordinate ({stub}) at ({_fmt(sx)},{_fmt(anchor_y(out.source))});")
            branches[out.source].append(_Branch(out.source, -1.0, -sx, stub))
            lines.append(rf"  \draw ({a}) -- ({stub}) -- ({stub} |- {tip}) -- ({tip}) {term};")
        else:
            _, lv, sk, t, d = route
            stub, track = via_track(out.source, lv, sk, t, f"out{i}")
            drop = f"out{i}d"
            lines.append(rf"  \coordinate ({drop}) at ({_fmt(x_out - 0.6 - d * PIN_GAP)},{_fmt(t)});")
            lines.append(rf"  \draw ({a}) -- ({stub}) -- ({track}) -- ({drop}) -- ({drop} |- {tip}) -- ({tip}) {term};")

    # A signal that splits gets a dot wherever a branch leaves the shared line,
    # i.e. at every bend except the farthest one, where the line simply turns.
    dots = []
    counts = signal_fanout(netlist)
    for src, bs in branches.items():
        if counts.get(src, 0) < 2:
            continue
        ordered = sorted(bs, key=lambda b: (b.level, -b.offset))
        for b in ordered[:-1]:
            if b.bend:
                dots.append(rf"  \node[circ] at ({anchor(src)} -| {b.bend}) {{}};")
    if dots:
        lines.append("  % Junctions")
        lines.extend(dict.fromkeys(dots))

    lines.append(r"\end{circuitikz}")
    environment = "\n".join(lines)
    return LatexResult(document=DOCUMENT_TEMPLATE % environment, environment=environment)


def _block_lines(gate, n: str, x: float, y: float) -> list[str]:
    """A block as a rectangle with its type inside, pin names at each pin, and a clock triangle on CLK."""
    ins = blocks.pin_names(gate)
    outs = blocks.output_pins(gate)
    rows = max(len(ins), len(outs), 2)
    h = rows * BLOCK_PIN + 0.4
    label = escape_text(blocks.SPECS[gate.type].short.upper())
    if blocks.width_of(gate) > 1:
        label += f" ({blocks.width_of(gate)}-bit)"
    lines = [
        rf"  \node[draw, thick, minimum width={_fmt(BLOCK_W)}cm, minimum height={_fmt(h)}cm, align=center, font=\scriptsize] ({n}) at ({_fmt(x)},{_fmt(y)}) {{{label}}};",
        rf"  \node[above, font=\scriptsize] at ({n}.north) {{{escape_text(gate.id)}}};",
    ]

    def offset(k: int, count: int) -> float:
        return ((count - 1) / 2 - k) * BLOCK_PIN

    for k, p in enumerate(ins):
        lines.append(rf"  \coordinate ({n}-i{k}) at ($({n}.west)+(0,{_fmt(offset(k, len(ins)))})$);")
        if p in blocks.CLOCK_PINS:
            lines.append(
                rf"  \draw ($({n}-i{k})+(0,0.13)$) -- ($({n}-i{k})+(0.18,0)$) -- ($({n}-i{k})+(0,-0.13)$);"
            )
        else:
            lines.append(rf"  \node[right, font=\tiny] at ({n}-i{k}) {{{escape_text(p)}}};")
    for k, p in enumerate(outs):
        lines.append(rf"  \coordinate ({n}-o{k}) at ($({n}.east)+(0,{_fmt(offset(k, len(outs)))})$);")
        text = r"$\overline{Q}$" if p == "QN" else escape_text(p)
        lines.append(rf"  \node[left, font=\tiny] at ({n}-o{k}) {{{text}}};")
    return lines
