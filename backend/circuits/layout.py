"""Deterministic placement of a netlist on a grid, shared by every drawn view.

Circuit inputs sit in column 0 on the left; each gate goes in the column one
past its deepest source, so signals always flow left to right. Within a column,
gates are placed at the average height of their sources (which keeps straight
wires straight) and pushed apart when they would overlap. Columns with more
incoming wires get wider gaps so each wire can turn at its own x position.

Units are abstract (CircuiTikZ uses them as centimetres); y grows upward and
the first input is at y = 0.
"""

from collections import defaultdict
from dataclasses import dataclass

from backend.circuits.graph import base, gate_levels
from backend.circuits.schemas import Gate, Netlist

INPUT_SPACING = 1.5
GATE_SPACING = 2.0
COLUMN_GAP = 2.4
PIN_GAP = 0.3
OUTPUT_GAP = 2.0


@dataclass
class Layout:
    levels: dict[str, int]  # gate id -> column
    columns: dict[int, list[Gate]]  # column -> gates, top to bottom
    x: dict[int, float]  # column -> x position
    y: dict[str, float]  # input name or gate id -> y position
    x_out: float  # x position of the output terminals

    @property
    def max_level(self) -> int:
        return max(self.levels.values())


def _pins(gate: Gate) -> int:
    """Pins down the taller side of a part (blocks can have more outputs than inputs)."""
    from backend.circuits.blocks import is_block, output_pins

    return max(len(gate.inputs), len(output_pins(gate)) if is_block(gate.type) else 1)


def _place_gates(netlist: Netlist, levels: dict[str, int]) -> dict[str, float]:
    y = {s: -i * INPUT_SPACING for i, s in enumerate(netlist.inputs)}
    by_level: dict[int, list[Gate]] = defaultdict(list)
    for gate in netlist.gates:
        by_level[levels[gate.id]].append(gate)

    def mean_y(gate: Gate) -> float:
        # Sources not placed yet are feedback wires from further right; they do not pull the gate.
        ys = [y[base(s)] for s in gate.inputs if base(s) in y]
        return sum(ys) / len(ys) if ys else 0.0

    for level in sorted(by_level):
        column = sorted(by_level[level], key=lambda g: -mean_y(g))
        prev: Gate | None = None
        for gate in column:
            target = mean_y(gate)
            if prev is not None:
                gap = max(GATE_SPACING, 0.5 * (_pins(gate) + _pins(prev)) + 0.6)
                target = min(target, y[prev.id] - gap)
            y[gate.id] = target
            prev = gate
    return y


def layout_netlist(netlist: Netlist) -> Layout:
    levels = gate_levels(netlist)
    y = _place_gates(netlist, levels)

    columns: dict[int, list[Gate]] = defaultdict(list)
    for gate in netlist.gates:
        columns[levels[gate.id]].append(gate)
    for gates in columns.values():
        gates.sort(key=lambda g: -y[g.id])

    max_level = max(levels.values())
    x = {0: 0.0}
    for level in range(1, max_level + 1):
        pins = sum(len(g.inputs) for g in columns.get(level, []))
        x[level] = x[level - 1] + COLUMN_GAP + PIN_GAP * pins
    return Layout(levels=levels, columns=dict(columns), x=x, y=y, x_out=x[max_level] + OUTPUT_GAP)
