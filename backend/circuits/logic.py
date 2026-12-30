"""Exact analysis of a netlist: expressions, truth or state table, and a timing run.

This runs in code rather than in the model so the logic in the description can
never be hallucinated. Combinational circuits get output expressions and a truth
table. Circuits with state elements (flip-flops, latches, registers, counters,
shift registers) also get next-state equations, a state table (inputs and
present state -> next state and outputs) and a cycle-by-cycle timing run from
the reset state. Clock pins are not treated as data: every state element is
assumed to update on the same clock edge.
"""

import itertools
import re

from backend.circuits import blocks
from backend.circuits.graph import topological_order
from backend.circuits.texutil import escape_text, math_name
from backend.circuits.schemas import Gate, LogicAnalysis, Netlist, OutputExpression, TimingDiagram, TruthTable

_TEXT_OP = {"AND": "AND", "OR": "OR", "XOR": "XOR", "NAND": "AND", "NOR": "OR", "XNOR": "XOR"}
_LATEX_OP = {"AND": r" \cdot ", "OR": " + ", "XOR": r" \oplus ", "NAND": r" \cdot ", "NOR": " + ", "XNOR": r" \oplus "}
_INVERTED = {"NOT", "NAND", "NOR", "XNOR"}
TIMING_CYCLES = 8
EXPR_LIMIT = 2000  # characters; longer expressions are named instead of spelled out


def evaluate_gate(gate_type: str, values: list[int], mask: int = 1) -> int:
    match gate_type:
        case "AND":
            r = mask
            for v in values:
                r &= v
            return r
        case "OR":
            r = 0
            for v in values:
                r |= v
            return r & mask
        case "NOT":
            return ~values[0] & mask
        case "BUF":
            return values[0] & mask
        case "NAND":
            return ~evaluate_gate("AND", values, mask) & mask
        case "NOR":
            return ~evaluate_gate("OR", values, mask) & mask
        case "XOR":
            r = 0
            for v in values:
                r ^= v
            return r & mask
        case "XNOR":
            return ~evaluate_gate("XOR", values, mask) & mask
    raise ValueError(f"Unknown gate type {gate_type}")


# --- Widths ------------------------------------------------------------------------------


def signal_widths(netlist: Netlist) -> dict[str, int]:
    """Bit width of every signal: block outputs from the block, inputs from the widest pin they feed."""
    gates = {g.id: g for g in netlist.gates}
    w: dict[str, int] = {}
    for g in netlist.gates:
        if blocks.is_block(g.type):
            for k, pin in enumerate(blocks.output_pins(g)):
                w[g.id if k == 0 else f"{g.id}.{pin}"] = blocks.output_width(g, pin)
    # Input widths from block word pins.
    for s in netlist.inputs:
        w.setdefault(s, 1)
    for g in netlist.gates:
        if blocks.is_block(g.type) and blocks.SPECS[g.type].word:
            for s, pin in zip(g.inputs, blocks.pin_names(g)):
                if pin in blocks.SPECS[g.type].word_pins and s in netlist.inputs:
                    w[s] = max(w[s], blocks.width_of(g))
    try:
        order = topological_order(netlist)
    except Exception:
        order = netlist.gates
    for g in order:
        if not blocks.is_block(g.type):
            w[g.id] = max((w.get(s, 1) for s in g.inputs), default=1)
    for gid in gates:
        w.setdefault(gid, 1)
    return w


# --- Simulation ----------------------------------------------------------------------------


def simulate(netlist: Netlist, assignment: dict[str, int], state: dict[str, int] | None = None) -> dict[str, int]:
    """Value of every signal for one input assignment (and one present state of the state elements)."""
    widths = signal_widths(netlist)
    state = state or {}
    values = dict(assignment)
    gates = topological_order(netlist)
    # State element outputs exist before anything else is evaluated.
    for g in gates:
        if blocks.is_sequential(g.type):
            outs = blocks.evaluate_block(g, {}, state.get(g.id, 0))
            for k, pin in enumerate(blocks.output_pins(g)):
                values[g.id if k == 0 else f"{g.id}.{pin}"] = outs[pin]
    for g in gates:
        if blocks.is_sequential(g.type):
            continue
        if blocks.is_block(g.type):
            pins = dict(zip(blocks.pin_names(g), (values.get(s, 0) for s in g.inputs)))
            outs = blocks.evaluate_block(g, pins, None)
            for k, pin in enumerate(blocks.output_pins(g)):
                values[g.id if k == 0 else f"{g.id}.{pin}"] = outs[pin]
        else:
            mask = (1 << widths.get(g.id, 1)) - 1
            values[g.id] = evaluate_gate(g.type, [values.get(s, 0) for s in g.inputs], mask)
    return values


def step(netlist: Netlist, assignment: dict[str, int], state: dict[str, int]) -> tuple[dict[str, int], dict[str, int]]:
    """One clock cycle: signal values now, and the state after the clock edge."""
    values = simulate(netlist, assignment, state)
    new = {}
    for g in netlist.gates:
        if blocks.is_sequential(g.type):
            pins = {p: values.get(s, 0) for p, s in zip(blocks.pin_names(g), g.inputs) if p not in blocks.CLOCK_PINS}
            new[g.id] = blocks.next_state(g, pins, state.get(g.id, 0))
    return values, new


# --- Expressions ---------------------------------------------------------------------------


class _Expr:
    """Text and LaTeX for every signal, built in dependency order."""

    def __init__(self, netlist: Netlist):
        self.text: dict[str, str] = {s: s for s in netlist.inputs}
        self.latex: dict[str, str] = {s: math_name(s) for s in netlist.inputs}
        self.t_atomic = set(netlist.inputs)
        self.l_atomic = set(netlist.inputs)
        for g in netlist.gates:
            if blocks.is_sequential(g.type):
                self._state(g)
        for g in topological_order(netlist):
            if blocks.is_sequential(g.type):
                continue
            if blocks.is_block(g.type):
                self._block(g)
            else:
                self._gate(g)

    def t(self, s: str) -> str:
        return self.text[s] if s in self.t_atomic else f"({self.text[s]})"

    def l(self, s: str) -> str:  # noqa: E743
        return self.latex[s] if s in self.l_atomic else rf"\left({self.latex[s]}\right)"

    def _set(self, sig: str, text: str, latex: str, atomic: bool = False) -> None:
        if len(text) > EXPR_LIMIT or len(latex) > EXPR_LIMIT:
            # Reconvergent fan-out can double an expression at every stage. Past the limit, refer to
            # the signal by name so analysis stays bounded however the circuit is wired.
            text, latex, atomic = sig, rf"\mathrm{{{escape_text(sig)}}}", True
        self.text[sig], self.latex[sig] = text, latex
        if atomic:
            self.t_atomic.add(sig)
            self.l_atomic.add(sig)

    def _state(self, g: Gate) -> None:
        # A state element's output is a state variable named after it.
        outs = blocks.output_pins(g)
        self._set(g.id, g.id, math_name(g.id), atomic=True)
        for pin in outs[1:]:
            sig = f"{g.id}.{pin}"
            if pin == "QN":
                self._set(sig, f"NOT {g.id}", rf"\overline{{{math_name(g.id)}}}", atomic=False)
                self.l_atomic.add(sig)
            else:
                self._set(sig, f"{g.id}.{pin}", rf"\mathrm{{{g.id}.{pin}}}", atomic=True)

    def _gate(self, g: Gate) -> None:
        if g.type == "BUF":
            src = g.inputs[0]
            self.text[g.id], self.latex[g.id] = self.text[src], self.latex[src]
            if src in self.t_atomic:
                self.t_atomic.add(g.id)
            if src in self.l_atomic:
                self.l_atomic.add(g.id)
            return
        t_parts = [self.t(s) for s in g.inputs]
        if g.type == "NOT":
            text = f"NOT {t_parts[0]}"
            l_inner = self.latex[g.inputs[0]]
        else:
            joined = f" {_TEXT_OP[g.type]} ".join(t_parts)
            text = f"NOT ({joined})" if g.type in _INVERTED else joined
            l_inner = _LATEX_OP[g.type].join(self.l(s) for s in g.inputs)
        if g.type in _INVERTED:
            self._set(g.id, text, rf"\overline{{{l_inner}}}")
            self.l_atomic.add(g.id)
        else:
            self._set(g.id, text, l_inner)

    def _block(self, g: Gate) -> None:
        pins = dict(zip(blocks.pin_names(g), g.inputs))
        outs = blocks.output_pins(g)
        sig = lambda pin: g.id if pin == outs[0] else f"{g.id}.{pin}"  # noqa: E731
        sel = sorted((p for p in pins if re.fullmatch(r"S\d+", p)), key=lambda p: int(p[1:]))

        def literal(i: int) -> tuple[list[str], list[str]]:
            # Select inputs matching the binary number i (S0 is the lowest bit).
            t, l_ = [], []
            for p in sel:
                bit = (i >> int(p[1:])) & 1
                t.append(self.t(pins[p]) if bit else f"NOT {self.t(pins[p])}")
                l_.append(self.l(pins[p]) if bit else rf"\overline{{{self.latex[pins[p]]}}}")
            return t, l_

        if g.type == "MUX":
            data = sorted((p for p in pins if re.fullmatch(r"D\d+", p)), key=lambda p: int(p[1:]))
            terms_t, terms_l = [], []
            for p in data:
                lt, ll = literal(int(p[1:]))
                terms_t.append("(" + " AND ".join(lt + [self.t(pins[p])]) + ")")
                terms_l.append(r" \cdot ".join(ll + [self.l(pins[p])]))
            self._set(sig("Y"), " OR ".join(terms_t), " + ".join(terms_l))
        elif g.type in ("DECODER", "DEMUX"):
            en = pins.get("EN") or pins.get("D")
            for i, y in enumerate(outs):
                lt, ll = literal(i)
                if en:
                    lt, ll = lt + [self.t(en)], ll + [self.l(en)]
                self._set(sig(y), " AND ".join(lt), r" \cdot ".join(ll))
        elif g.type == "ENCODER":
            data = sorted((p for p in pins if re.fullmatch(r"D\d+", p)), key=lambda p: int(p[1:]))
            for k, y in enumerate(outs[:-1]):
                self._set(sig(y), f"bit {k} of the number of the highest active input among {', '.join(pins[p] for p in data)}",
                          rf"\mathrm{{bit}}_{{{k}}}(\mathrm{{highest}})")
            self._set(sig("V"), " OR ".join(self.t(pins[p]) for p in data), " + ".join(self.l(pins[p]) for p in data))
        elif g.type == "HALFADDER":
            a, b = pins["A"], pins["B"]
            self._set(sig("S"), f"{self.t(a)} XOR {self.t(b)}", rf"{self.l(a)} \oplus {self.l(b)}")
            self._set(sig("C"), f"{self.t(a)} AND {self.t(b)}", rf"{self.l(a)} \cdot {self.l(b)}")
        elif g.type == "FULLADDER":
            a, b, c = pins["A"], pins["B"], pins["CIN"]
            self._set(sig("S"), f"{self.t(a)} XOR {self.t(b)} XOR {self.t(c)}", rf"{self.l(a)} \oplus {self.l(b)} \oplus {self.l(c)}")
            self._set(sig("COUT"), f"({self.t(a)} AND {self.t(b)}) OR ({self.t(c)} AND ({self.t(a)} XOR {self.t(b)}))",
                      rf"{self.l(a)} \cdot {self.l(b)} + {self.l(c)} \cdot \left({self.l(a)} \oplus {self.l(b)}\right)")
        elif g.type == "ADDER":
            a, b = pins["A"], pins["B"]
            c = pins.get("CIN")
            t = f"{self.t(a)} + {self.t(b)}" + (f" + {self.t(c)}" if c else "")
            lx = f"{self.l(a)} + {self.l(b)}" + (f" + {self.l(c)}" if c else "")
            w = blocks.width_of(g)
            self._set(sig("S"), f"low {w} bits of the sum {t}", rf"\left({lx}\right) \bmod 2^{{{w}}}")
            self._set(sig("COUT"), f"carry out of the sum {t}", rf"\mathrm{{carry}}\left({lx}\right)")


def analyze(netlist: Netlist, max_inputs: int) -> LogicAnalysis:
    ex = _Expr(netlist)
    expressions = [
        OutputExpression(name=o.name, text=ex.text[o.source], latex=f"{math_name(o.name)} = {ex.latex[o.source]}")
        for o in netlist.outputs
    ]
    states = [g for g in netlist.gates if blocks.is_sequential(g.type)]
    widths = signal_widths(netlist)

    # Inputs that only drive clock pins are not data.
    clock_only = {
        s for s in netlist.inputs
        if all(p in blocks.CLOCK_PINS for g in netlist.gates for x, p in zip(g.inputs, blocks.pin_names(g)) if x == s)
        and any(p in blocks.CLOCK_PINS for g in netlist.gates for x, p in zip(g.inputs, blocks.pin_names(g)) if x == s)
    }
    data_inputs = [s for s in netlist.inputs if s not in clock_only]

    next_exprs = []
    for g in states:
        pin_text = {p: ex.text[s] for p, s in zip(blocks.pin_names(g), g.inputs) if p not in blocks.CLOCK_PINS}
        words = blocks.next_state_words(g, pin_text, g.id)
        next_exprs.append(OutputExpression(name=f"{g.id}+", text=words, latex=rf"{math_name(g.id)}^{{+}} = \text{{{_latex_safe(words)}}}"))

    bits = sum(widths.get(s, 1) for s in data_inputs) + sum(blocks.width_of(g) if blocks.SPECS[g.type].word else 1 for g in states)
    table, reason = None, None
    if bits > max_inputs:
        what = "inputs and state bits" if states else "inputs"
        reason = f"The circuit has {bits} {what} ({2 ** bits} rows); tables are shown for up to {max_inputs}."
    else:
        ranges = [range(1 << widths.get(s, 1)) for s in data_inputs]
        sranges = [range(1 << (blocks.width_of(g) if blocks.SPECS[g.type].word else 1)) for g in states]
        rows = []
        for combo in itertools.product(*ranges, *sranges):
            assign = dict(zip(data_inputs, combo[: len(data_inputs)]))
            assign.update({c: 0 for c in clock_only})
            present = {g.id: v for g, v in zip(states, combo[len(data_inputs):])}
            values, nxt = step(netlist, assign, present)
            rows.append(list(combo) + [nxt[g.id] for g in states] + [values.get(o.source, 0) for o in netlist.outputs])
        columns = data_inputs + [g.id for g in states] + [f"{g.id}+" for g in states] + [o.name for o in netlist.outputs]
        table = TruthTable(columns=columns, input_count=len(data_inputs) + len(states), rows=rows)

    timing = _timing(netlist, data_inputs, clock_only, states) if states else None
    return LogicAnalysis(
        expressions=expressions,
        truth_table=table,
        truth_table_omitted_reason=reason,
        sequential=bool(states),
        next_state=next_exprs,
        state_names=[g.id for g in states],
        timing=timing,
    )


def _latex_safe(text: str) -> str:
    return re.sub(r"([#$%&_{}])", r"\\\1", text)


def _timing(netlist: Netlist, data_inputs: list[str], clock_only: set[str], states: list[Gate]) -> TimingDiagram:
    """Run the circuit for a few clock cycles from the all-zero (reset) state.

    Inputs step through their combinations like a binary counter (the first input
    changes slowest), so every input is exercised. Reset and load pins are held
    low after the first cycle so counters and registers run.
    """
    widths = signal_widths(netlist)
    held_low = {
        s for s in data_inputs
        if any(p in ("RST", "LOAD") for g in netlist.gates for x, p in zip(g.inputs, blocks.pin_names(g)) if x == s)
        or re.fullmatch(r"(?i)(rst|reset|clr|clear|load|ld)n?", s)
    }
    enables = {
        s for s in data_inputs
        if s not in held_low and (
            any(p == "EN" for g in netlist.gates for x, p in zip(g.inputs, blocks.pin_names(g)) if x == s)
            or re.fullmatch(r"(?i)(en|enable|ce)", s)
        )
    }
    driven = [s for s in data_inputs if s not in held_low and s not in enables]
    state = {g.id: 0 for g in states}
    rows = []
    for cycle in range(TIMING_CYCLES):
        assign = {c: 1 for c in clock_only}
        n = cycle
        for s in reversed(driven):
            w = widths.get(s, 1)
            assign[s] = n & ((1 << w) - 1)
            n >>= w
        for s in held_low:
            assign[s] = 0
        for s in enables:
            assign[s] = 1
        values, new = step(netlist, assign, state)
        rows.append([cycle] + [assign[s] for s in data_inputs] + [state[g.id] for g in states]
                    + [values.get(o.source, 0) for o in netlist.outputs])
        state = new
    columns = ["Cycle"] + data_inputs + [g.id for g in states] + [o.name for o in netlist.outputs]
    groups = ["cycle"] + ["input"] * len(data_inputs) + ["state"] * len(states) + ["output"] * len(netlist.outputs)
    held = sorted(held_low)
    en = sorted(enables)
    note = (
        f"Starts with every state element at 0. Each row is one clock cycle: the inputs during the cycle, the state "
        f"before the clock edge, and the outputs during the cycle."
        + (f" {', '.join(held)} {'is' if len(held) == 1 else 'are'} held at 0." if held else "")
        + (f" {', '.join(en)} {'is' if len(en) == 1 else 'are'} held at 1." if en else "")
        + (f" Clock inputs ({', '.join(sorted(clock_only))}) tick once per row." if clock_only else "")
    )
    return TimingDiagram(columns=columns, groups=groups, rows=rows, note=note)
