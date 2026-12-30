"""Graph helpers over a netlist: dependency order, feedback through state elements, layout columns.

A signal may name a block output ("DFF1.QN"); for ordering only the part it
comes from matters. Wires into a state element (flip-flop, latch, register,
counter) that close a loop are feedback: the loop is broken there, because the
state element only changes on its clock. A loop through basic gates alone is
still an error.
"""

from backend.circuits.blocks import is_sequential, split
from backend.circuits.schemas import Gate, Netlist


class CycleError(ValueError):
    pass


def base(signal: str) -> str:
    return split(signal)[0]


def feedback_edges(netlist: Netlist) -> set[tuple[str, int]]:
    """(gate id, pin index) of every wire into a state element that comes back from later in the circuit."""
    gates = {g.id: g for g in netlist.gates}
    succ: dict[str, set[str]] = {gid: set() for gid in gates}
    for g in netlist.gates:
        for s in g.inputs:
            b = base(s)
            if b in gates:
                succ[b].add(g.id)

    def reaches(start: str, goal: str) -> bool:
        seen, stack = set(), [start]
        while stack:
            n = stack.pop()
            if n == goal:
                return True
            if n in seen:
                continue
            seen.add(n)
            stack.extend(succ.get(n, ()))
        return False

    out = set()
    for g in netlist.gates:
        if not is_sequential(g.type):
            continue
        for k, s in enumerate(g.inputs):
            b = base(s)
            if b in gates and (b == g.id or reaches(g.id, b)):
                out.add((g.id, k))
    return out


def topological_order(netlist: Netlist) -> list[Gate]:
    """Gates ordered so every gate comes after the gates that feed it (feedback wires ignored)."""
    gates = {g.id: g for g in netlist.gates}
    fb = feedback_edges(netlist)
    deps = {
        g.id: {base(s) for k, s in enumerate(g.inputs) if base(s) in gates and (g.id, k) not in fb} for g in netlist.gates
    }
    order: list[Gate] = []
    ready = [g.id for g in netlist.gates if not deps[g.id]]
    while ready:
        gid = ready.pop(0)
        order.append(gates[gid])
        for other, d in deps.items():
            if gid in d:
                d.discard(gid)
                if not d:
                    ready.append(other)
    if len(order) != len(gates):
        stuck = sorted(gid for gid, d in deps.items() if d)
        raise CycleError(
            f"Feedback loop through {', '.join(stuck)} with no flip-flop, latch or register in it. "
            "Draw a cross-coupled latch as an SRLATCH or DLATCH block."
        )
    return order


def gate_levels(netlist: Netlist) -> dict[str, int]:
    """Column for each gate: 1 + the deepest column among its sources (circuit inputs are column 0)."""
    fb = feedback_edges(netlist)
    levels: dict[str, int] = {}
    for gate in topological_order(netlist):
        srcs = [base(s) for k, s in enumerate(gate.inputs) if (gate.id, k) not in fb]
        levels[gate.id] = 1 + max((levels.get(s, 0) for s in srcs), default=0)
    return levels


def fanout(netlist: Netlist) -> dict[str, int]:
    """How many gate pins and outputs each signal (by part, so DFF1.QN counts for DFF1) drives."""
    counts = {s: 0 for s in netlist.inputs} | {g.id: 0 for g in netlist.gates}
    for gate in netlist.gates:
        for s in gate.inputs:
            counts[base(s)] = counts.get(base(s), 0) + 1
    for out in netlist.outputs:
        counts[base(out.source)] = counts.get(base(out.source), 0) + 1
    return counts


def signal_fanout(netlist: Netlist) -> dict[str, int]:
    """Like fanout, but per exact signal (DFF1 and DFF1.QN separately), for drawing junction dots."""
    counts: dict[str, int] = {}
    for gate in netlist.gates:
        for s in gate.inputs:
            counts[s] = counts.get(s, 0) + 1
    for out in netlist.outputs:
        counts[out.source] = counts.get(out.source, 0) + 1
    return counts
