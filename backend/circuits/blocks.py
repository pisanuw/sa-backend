"""Building blocks beyond basic gates: what pins each has, what it outputs, and how it behaves.

A block is a `Gate` whose `type` is one of the names below. Its `inputs` are
matched to pin names: either the gate's own `pins` list, or the default pins for
that many inputs. A block's outputs are named pins too; a signal "FF1" means the
block's first output and "FF1.QN" a named one.

Values are integers: 1-bit signals are 0/1, and multi-bit blocks (registers,
counters, shift registers, adders with `width` > 1) carry whole words.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

BASIC_GATES = ("AND", "OR", "NOT", "NAND", "NOR", "XOR", "XNOR", "BUF")
CLOCK_PINS = {"CLK"}


@dataclass(frozen=True)
class BlockSpec:
    name: str  # spoken name
    short: str  # braille / box label, lowercase, short
    sequential: bool
    required: tuple[str, ...]  # input pins in order (may be empty for variable-size blocks)
    optional: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    word: bool = False  # data pins and outputs are `width` bits wide
    word_pins: frozenset[str] = field(default_factory=frozenset)  # pins that are words when word=True
    word_outputs: frozenset[str] = field(default_factory=frozenset)


SPECS: dict[str, BlockSpec] = {
    # Combinational
    "MUX": BlockSpec("multiplexer", "mux", False, ()),  # D0..Dn-1 then S0..Sk-1, sized by input count
    "DEMUX": BlockSpec("demultiplexer", "demux", False, ()),  # D then S0..Sk-1
    "DECODER": BlockSpec("decoder", "dec", False, ()),  # S0..Sk-1 [EN]
    "ENCODER": BlockSpec("priority encoder", "enc", False, ()),  # D0..Dn-1 -> Y0..Yk-1, V
    "HALFADDER": BlockSpec("half adder", "ha", False, ("A", "B"), outputs=("S", "C")),
    "FULLADDER": BlockSpec("full adder", "fa", False, ("A", "B", "CIN"), outputs=("S", "COUT")),
    "ADDER": BlockSpec("adder", "add", False, ("A", "B"), ("CIN",), ("S", "COUT"), True,
                       frozenset({"A", "B"}), frozenset({"S"})),
    # Sequential (state elements)
    "DFF": BlockSpec("D flip-flop", "dff", True, ("D", "CLK"), ("EN", "RST"), ("Q", "QN")),
    "JKFF": BlockSpec("JK flip-flop", "jkff", True, ("J", "K", "CLK"), ("RST",), ("Q", "QN")),
    "TFF": BlockSpec("T flip-flop", "tff", True, ("T", "CLK"), ("RST",), ("Q", "QN")),
    "SRLATCH": BlockSpec("SR latch", "sr", True, ("S", "R"), (), ("Q", "QN")),
    "DLATCH": BlockSpec("D latch", "dlat", True, ("D", "EN"), (), ("Q", "QN")),
    "REG": BlockSpec("register", "reg", True, ("D", "CLK"), ("EN", "RST"), ("Q",), True,
                     frozenset({"D"}), frozenset({"Q"})),
    "COUNTER": BlockSpec("counter", "cnt", True, ("CLK",), ("EN", "RST", "LOAD", "D"), ("Q", "TC"), True,
                         frozenset({"D"}), frozenset({"Q"})),
    "SHIFTREG": BlockSpec("shift register", "shr", True, ("SIN", "CLK"), ("EN", "RST"), ("Q", "SOUT"), True,
                          frozenset(), frozenset({"Q"})),
}

ALL_TYPES = BASIC_GATES + tuple(SPECS)


def is_block(gate_type: str) -> bool:
    return gate_type in SPECS


def is_sequential(gate_type: str) -> bool:
    return gate_type in SPECS and SPECS[gate_type].sequential


def type_name(gate_type: str) -> str:
    """How to say the type: 'AND gate', 'D flip-flop', '4-to-1 multiplexer' (sizing is added elsewhere)."""
    return SPECS[gate_type].name if gate_type in SPECS else f"{gate_type} gate"


def split(signal: str) -> tuple[str, str | None]:
    """'FF1.QN' -> ('FF1', 'QN'); 'A' -> ('A', None)."""
    if "." in signal:
        base, pin = signal.rsplit(".", 1)
        if base and pin:
            return base, pin.upper()
    return signal, None


def _log2(n: int) -> int | None:
    k = n.bit_length() - 1
    return k if n > 0 and 1 << k == n else None


def mux_size(n_inputs: int) -> int | None:
    """Data inputs of a MUX with this many input pins (n data + log2 n selects), or None."""
    for n in (2, 4, 8, 16):
        if n + _log2(n) == n_inputs:
            return n
    return None


def default_pins(gate_type: str, n_inputs: int) -> list[str] | None:
    """Pin names for a block with this many inputs when the netlist gives none. None if the count does not fit."""
    if gate_type == "MUX":
        n = mux_size(n_inputs)
        return None if n is None else [f"D{i}" for i in range(n)] + [f"S{i}" for i in range(_log2(n))]
    if gate_type == "DEMUX":
        return ["D"] + [f"S{i}" for i in range(n_inputs - 1)] if 2 <= n_inputs <= 5 else None
    if gate_type == "DECODER":
        return [f"S{i}" for i in range(n_inputs)] if 1 <= n_inputs <= 4 else None
    if gate_type == "ENCODER":
        return [f"D{i}" for i in range(n_inputs)] if n_inputs in (2, 4, 8) else None
    spec = SPECS[gate_type]
    pins = list(spec.required)
    for extra in spec.optional:
        if len(pins) >= n_inputs:
            break
        pins.append(extra)
    return pins if len(pins) == n_inputs else None


def expected_pins(gate_type: str) -> str:
    """Human description of the pins a block takes, for error messages and prompts."""
    if gate_type == "MUX":
        return "data inputs D0, D1, ... then select inputs S0 (lowest bit), S1, ...; 2, 4, 8 or 16 data inputs"
    if gate_type == "DEMUX":
        return "D, then select inputs S0, S1, ..."
    if gate_type == "DECODER":
        return "select inputs S0, S1, ... (1 to 4), optionally EN"
    if gate_type == "ENCODER":
        return "inputs D0, D1, ... (2, 4 or 8)"
    spec = SPECS[gate_type]
    text = ", ".join(spec.required)
    if spec.optional:
        text += f"; optional {', '.join(spec.optional)}"
    return text


def pin_names(gate) -> list[str]:
    """The pin name of each entry of gate.inputs (basic gates: 'IN1', 'IN2', ...)."""
    if not is_block(gate.type):
        return [f"IN{i + 1}" for i in range(len(gate.inputs))]
    if gate.pins and len(gate.pins) == len(gate.inputs):
        return [p.strip().upper() for p in gate.pins]
    return default_pins(gate.type, len(gate.inputs)) or [f"IN{i + 1}" for i in range(len(gate.inputs))]


def allowed_pins(gate) -> set[str] | None:
    """Pin names this block accepts, or None when any well-formed name is fine (sized blocks check themselves)."""
    if gate.type in ("MUX", "DEMUX", "DECODER", "ENCODER"):
        return None
    spec = SPECS[gate.type]
    return set(spec.required) | set(spec.optional)


def output_pins(gate) -> list[str]:
    """Names of a gate's outputs; the first is what a bare reference to the gate means."""
    if not is_block(gate.type):
        return ["Y"]
    pins = pin_names(gate)
    if gate.type == "DEMUX":
        k = sum(1 for p in pins if re.fullmatch(r"S\d+", p))
        return [f"Y{i}" for i in range(1 << k)]
    if gate.type == "DECODER":
        k = sum(1 for p in pins if re.fullmatch(r"S\d+", p))
        return [f"Y{i}" for i in range(1 << k)]
    if gate.type == "ENCODER":
        n = sum(1 for p in pins if re.fullmatch(r"D\d+", p))
        k = max(1, (n - 1).bit_length())
        return [f"Y{i}" for i in range(k)] + ["V"]
    if gate.type == "MUX":
        return ["Y"]
    return list(SPECS[gate.type].outputs)


def width_of(gate) -> int:
    return max(1, int(gate.width or 1)) if is_block(gate.type) and SPECS[gate.type].word else 1


def output_width(gate, pin: str) -> int:
    if is_block(gate.type) and SPECS[gate.type].word and pin in SPECS[gate.type].word_outputs:
        return width_of(gate)
    return 1


def sized_name(gate) -> str:
    """'4-to-1 multiplexer', '2-to-4 decoder', '4-bit counter', 'D flip-flop', 'AND gate'."""
    t = gate.type
    if t == "MUX":
        n = sum(1 for p in pin_names(gate) if re.fullmatch(r"D\d+", p))
        return f"{n}-to-1 multiplexer"
    if t == "DEMUX":
        return f"1-to-{len(output_pins(gate))} demultiplexer"
    if t == "DECODER":
        k = sum(1 for p in pin_names(gate) if re.fullmatch(r"S\d+", p))
        return f"{k}-to-{1 << k} decoder"
    if t == "ENCODER":
        n = sum(1 for p in pin_names(gate) if re.fullmatch(r"D\d+", p))
        return f"{n}-to-{len(output_pins(gate)) - 1} priority encoder"
    if is_block(t) and SPECS[t].word and width_of(gate) > 1:
        return f"{width_of(gate)}-bit {SPECS[t].name}"
    return type_name(t)


# --- Behaviour ---------------------------------------------------------------------------


def evaluate_block(gate, pins: dict[str, int], state: int | None) -> dict[str, int]:
    """Output pin values of a block. `pins` maps pin name -> value; `state` is the stored value of a state element."""
    t = gate.type
    w = width_of(gate)
    mask = (1 << w) - 1

    def sel(prefix: str = "S") -> int:
        return sum((pins[p] & 1) << int(p[1:]) for p in pins if re.fullmatch(rf"{prefix}\d+", p))

    if t == "MUX":
        return {"Y": pins.get(f"D{sel()}", 0)}
    if t == "DEMUX":
        s = sel()
        return {y: (pins.get("D", 0) if i == s else 0) for i, y in enumerate(output_pins(gate))}
    if t == "DECODER":
        s, en = sel(), pins.get("EN", 1) & 1
        return {y: int(en and i == s) for i, y in enumerate(output_pins(gate))}
    if t == "ENCODER":
        outs = output_pins(gate)
        active = [int(p[1:]) for p, v in pins.items() if re.fullmatch(r"D\d+", p) and v & 1]
        top = max(active) if active else 0
        r = {y: (top >> i) & 1 for i, y in enumerate(outs[:-1])}
        r["V"] = int(bool(active))
        return r
    if t == "HALFADDER":
        a, b = pins["A"] & 1, pins["B"] & 1
        return {"S": a ^ b, "C": a & b}
    if t == "FULLADDER":
        total = (pins["A"] & 1) + (pins["B"] & 1) + (pins["CIN"] & 1)
        return {"S": total & 1, "COUT": total >> 1}
    if t == "ADDER":
        total = (pins["A"] & mask) + (pins["B"] & mask) + (pins.get("CIN", 0) & 1)
        return {"S": total & mask, "COUT": (total >> w) & 1}
    # State elements: outputs follow the stored state.
    q = state or 0
    if t in ("DFF", "JKFF", "TFF", "SRLATCH", "DLATCH"):
        return {"Q": q & 1, "QN": 1 - (q & 1)}
    if t == "REG":
        return {"Q": q & mask}
    if t == "COUNTER":
        return {"Q": q & mask, "TC": int((q & mask) == mask)}
    if t == "SHIFTREG":
        return {"Q": q & mask, "SOUT": (q >> (w - 1)) & 1}
    raise ValueError(f"Unknown block {t}")


def next_state(gate, pins: dict[str, int], state: int) -> int:
    """Stored value after the next clock edge (latches: after the enable/set/reset takes effect)."""
    t = gate.type
    w = width_of(gate)
    mask = (1 << w) - 1
    q = state
    if pins.get("RST", 0) & 1:
        return 0
    if "EN" in pins and t not in ("DLATCH",) and not pins["EN"] & 1:
        return q
    if t == "DFF":
        return pins["D"] & 1
    if t == "JKFF":
        j, k = pins["J"] & 1, pins["K"] & 1
        return (j & (1 - q)) | ((1 - k) & q)
    if t == "TFF":
        return q ^ (pins["T"] & 1)
    if t == "SRLATCH":
        s, r = pins["S"] & 1, pins["R"] & 1
        return 1 if s and not r else 0 if r and not s else q  # S = R = 1 is not allowed; keeps state here
    if t == "DLATCH":
        return pins["D"] & 1 if pins["EN"] & 1 else q
    if t == "REG":
        return pins["D"] & mask
    if t == "COUNTER":
        if pins.get("LOAD", 0) & 1:
            return pins.get("D", 0) & mask
        return (q + 1) & mask
    if t == "SHIFTREG":
        return ((q << 1) | (pins["SIN"] & 1)) & mask
    return q


def next_state_words(gate, pin_text: dict[str, str], q: str) -> str:
    """Next-state equation in words, using the source expressions on each pin."""
    t = gate.type
    # Parentheses only around compound expressions: "NOT K", but "NOT (A AND B)".
    p = {k: (f"({v})" if " " in v.strip() and not (v.startswith("(") and v.endswith(")")) else v)
         for k, v in pin_text.items()}
    if t == "DFF":
        core = pin_text["D"]
    elif t == "JKFF":
        core = f"({p['J']} AND NOT {q}) OR (NOT {p['K']} AND {q})"
    elif t == "TFF":
        core = f"{q} XOR {p['T']}"
    elif t == "SRLATCH":
        core = f"{p['S']} OR (NOT {p['R']} AND {q})"
    elif t == "DLATCH":
        core = f"{p['D']} if {p['EN']} = 1, else {q}"
    elif t == "REG":
        core = pin_text["D"]
    elif t == "COUNTER":
        core = f"{q} + 1"
        if "LOAD" in p:
            core = f"{p.get('D', '0')} if {p['LOAD']} = 1, else {q} + 1"
    elif t == "SHIFTREG":
        core = f"{q} shifted left by one, with {p['SIN']} shifted in"
    else:
        return q
    if "EN" in p and t != "DLATCH":
        core = f"{core} if {p['EN']} = 1, else {q}"
    if "RST" in p:
        core = f"0 if {p['RST']} = 1, else {core}"
    return core
