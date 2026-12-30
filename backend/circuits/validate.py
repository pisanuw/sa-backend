"""Clean up and check a netlist from the model before anything is generated from it."""

import re

from backend.circuits import blocks
from backend.circuits.graph import CycleError, base, fanout, topological_order
from backend.circuits.schemas import Netlist, Output, ValidationReport

LOW_CONFIDENCE = 0.6


def _type_name(gate_id: str, gate_type: str) -> int | None:
    """The number in a type-based id such as AND2, or None if the id is not of that form."""
    m = re.fullmatch(rf"{gate_type}([1-9][0-9]*)", gate_id)
    return int(m.group(1)) if m else None


def rename_gates(netlist: Netlist) -> dict[str, str]:
    """Give every gate a type-based id (AND1, OR1, NOT1, ...) so it is easy to remember.

    Gates that already have the right form for their type keep their id, so
    names stay stable across edits; the rest get the next free number for their
    type, in netlist order (left to right, then top to bottom). Wires, outputs
    and notes are updated to match. Modifies `netlist` and returns old -> new ids.
    """
    taken = set(netlist.inputs)
    used: dict[str, set[int]] = {}
    keep: set[str] = set()
    for g in netlist.gates:
        k = _type_name(g.id, g.type)
        if k is not None and k not in used.setdefault(g.type, set()) and g.id not in taken:
            used[g.type].add(k)
            keep.add(g.id)

    mapping: dict[str, str] = {}
    for g in netlist.gates:
        if g.id in keep:
            continue
        k = 1
        while k in used.setdefault(g.type, set()) or f"{g.type}{k}" in taken:
            k += 1
        used[g.type].add(k)
        mapping[g.id] = f"{g.type}{k}"
    if not mapping:
        return {}

    # Rename wires by position, so a gate id that is also an input name is not touched.
    gate_ids = {g.id for g in netlist.gates}

    def ren(s: str) -> str:
        b, pin = blocks.split(s)
        if b in gate_ids and b in mapping:
            return mapping[b] + (f".{pin}" if pin else "")
        return s

    for g in netlist.gates:
        g.inputs = [ren(s) for s in g.inputs]
    for o in netlist.outputs:
        o.source = ren(o.source)
    for g in netlist.gates:
        g.id = mapping.get(g.id, g.id)
    pattern = re.compile(r"\b(" + "|".join(re.escape(k) for k in sorted(mapping, key=len, reverse=True)) + r")\b")
    netlist.notes = [pattern.sub(lambda m: mapping[m.group(1)], n) for n in netlist.notes]
    return mapping


# Common labels for the same pin, as drawn in textbooks and slides.
_PIN_ALIASES = {
    "CLR": "RST", "RESET": "RST", "CLEAR": "RST",
    "CE": "EN", "ENABLE": "EN", "E": "EN",
    "CK": "CLK", "CLOCK": "CLK",
    "SI": "SIN", "SER": "SIN", "SO": "SOUT",
    "CI": "CIN", "C_IN": "CIN", "CARRYIN": "CIN",
    "LD": "LOAD",
}


def normalize_netlist(netlist: Netlist, rename: bool = True) -> Netlist:
    """Trim names, give gates type-based ids (unless `rename` is False) and fill in outputs the model forgot to list."""
    n = netlist.model_copy(deep=True)
    n.inputs = [s.strip() for s in n.inputs]
    for gate in n.gates:
        gate.id = gate.id.strip()
        gate.inputs = [s.strip() for s in gate.inputs]
    for out in n.outputs:
        out.name = out.name.strip()
        out.source = out.source.strip()
    for gate in n.gates:
        if blocks.is_block(gate.type):
            if gate.pins is not None:
                gate.pins = [_PIN_ALIASES.get(p.strip().upper(), p.strip().upper()) for p in gate.pins]
            else:
                # Spell the default pins out so the editor shows which signal is on which pin.
                gate.pins = blocks.default_pins(gate.type, len(gate.inputs))
        else:
            gate.pins = None
            gate.width = None
    _canonical_refs(n)

    # Duplicate gate ids are an error for validation to report, not something to rename around.
    ids = [g.id for g in n.gates]
    if rename and len(set(ids)) == len(ids) and all(ids):
        rename_gates(n)

    if not n.outputs and n.gates:
        # Any gate whose output goes nowhere is presumably a circuit output.
        used = {s for g in n.gates for s in g.inputs}
        sinks = [g.id for g in n.gates if g.id not in used]
        n.outputs = [Output(name="F" if i == 0 else f"F{i + 1}", source=gid) for i, gid in enumerate(sinks)]
        if n.outputs:
            n.notes.append("No outputs were labelled; unconnected gate outputs were named F, F2, ...")
    return n


def _canonical_refs(n: Netlist) -> None:
    """'dff1.qn' -> 'DFF1.QN' (pin in capitals) and 'DFF1.Q' -> 'DFF1' (a block's first output is the bare id)."""
    gates = {g.id: g for g in n.gates}
    folded = {g.id.lower(): g.id for g in n.gates}

    def canon(s: str) -> str:
        b, pin = blocks.split(s)
        if pin is None:
            return s
        b = b if b in gates else folded.get(b.lower(), b)
        if b not in gates:
            return s
        outs = blocks.output_pins(gates[b])
        return b if outs and pin == outs[0] else f"{b}.{pin}"

    for g in n.gates:
        g.inputs = [canon(s) for s in g.inputs]
    for o in n.outputs:
        o.source = canon(o.source)


def _article(gate_type: str) -> str:
    return "an" if gate_type in ("AND", "OR", "XOR", "XNOR") else "a"


def _check_block(gate, errors: list[str]) -> None:
    name = blocks.type_name(gate.type)
    a = "an" if name[0].lower() in "aeiou" else "a"
    if gate.pins is not None:
        if len(gate.pins) != len(gate.inputs):
            errors.append(f"{gate.id} lists {len(gate.pins)} pin names for {len(gate.inputs)} inputs.")
            return
        pins = [p.upper() for p in gate.pins]
        dup = sorted({p for p in pins if pins.count(p) > 1})
        if dup:
            errors.append(f"{gate.id} uses pin {', '.join(dup)} more than once.")
        allowed = blocks.allowed_pins(gate)
        if allowed is not None:
            bad = [p for p in pins if p not in allowed]
            missing = [p for p in blocks.SPECS[gate.type].required if p not in pins]
            if bad:
                errors.append(f"{gate.id} is {a} {name}, which has no pin {', '.join(bad)} (pins: {blocks.expected_pins(gate.type)}).")
            if missing:
                errors.append(f"{gate.id} is {a} {name} but nothing is connected to {', '.join(missing)}.")
        else:
            expect = blocks.default_pins(gate.type, len(gate.inputs))
            extra_en = gate.type == "DECODER" and "EN" in pins
            if expect is None and not extra_en or (expect and sorted(expect) != sorted(pins) and not extra_en):
                errors.append(f"{gate.id} is {a} {name} with pins {', '.join(pins)}; expected {blocks.expected_pins(gate.type)}.")
    elif blocks.default_pins(gate.type, len(gate.inputs)) is None:
        errors.append(f"{gate.id} is {a} {name} with {len(gate.inputs)} inputs; expected {blocks.expected_pins(gate.type)}.")


def validate_netlist(netlist: Netlist) -> ValidationReport:
    errors: list[str] = []
    warnings: list[str] = []

    if not netlist.is_logic_circuit or not netlist.gates:
        return ValidationReport(errors=["No logic gates or blocks were found in the image."])

    names = netlist.inputs + [g.id for g in netlist.gates]
    dupes = sorted({s for s in names if names.count(s) > 1})
    if dupes:
        errors.append(f"Names used more than once: {', '.join(dupes)}.")
    if any(not s for s in names):
        errors.append("An input or gate has an empty name.")

    gates = {g.id: g for g in netlist.gates}

    def known(s: str) -> bool:
        b, pin = blocks.split(s)
        if pin is None:
            return s in netlist.inputs or s in gates
        return b in gates and pin in blocks.output_pins(gates[b])

    for gate in netlist.gates:
        if blocks.is_block(gate.type):
            _check_block(gate, errors)
            for s in gate.inputs:
                if not known(s):
                    errors.append(f"{gate.id} has an input from '{s}', which is not a circuit input, part or block output.")
            continue
        if gate.type in ("NOT", "BUF"):
            if len(gate.inputs) != 1:
                errors.append(f"{gate.id} is {_article(gate.type)} {gate.type} gate but has {len(gate.inputs)} inputs (needs exactly 1).")
        elif len(gate.inputs) < 2:
            errors.append(f"{gate.id} is {_article(gate.type)} {gate.type} gate but has {len(gate.inputs)} input (needs at least 2).")
        for s in gate.inputs:
            if base(s) == gate.id:
                errors.append(f"{gate.id} feeds its own input.")
            elif not known(s):
                errors.append(f"{gate.id} has an input from '{s}', which is not a circuit input, part or block output.")

    if not netlist.outputs:
        errors.append("The circuit has no outputs.")
    out_names = [o.name for o in netlist.outputs]
    for out in netlist.outputs:
        if not known(out.source):
            errors.append(f"Output {out.name} comes from '{out.source}', which is not a circuit input, part or block output.")
        if out_names.count(out.name) > 1:
            errors.append(f"Output name {out.name} is used more than once.")

    if not errors:
        try:
            topological_order(netlist)
        except CycleError as e:
            errors.append(str(e))

    if not errors:
        counts = fanout(netlist)
        for s in netlist.inputs:
            if counts[s] == 0:
                warnings.append(f"Input {s} is not connected to anything.")
        for g in netlist.gates:
            if counts[g.id] == 0:
                warnings.append(f"The output of {g.id} is not connected to anything.")
        for g in netlist.gates:
            if blocks.is_sequential(g.type) and g.type not in ("SRLATCH", "DLATCH"):
                pins = blocks.pin_names(g)
                if "CLK" in pins and g.inputs[pins.index("CLK")] not in netlist.inputs:
                    warnings.append(f"The clock of {g.id} comes from {g.inputs[pins.index('CLK')]}, not a circuit input; timing assumes every clock ticks together.")

    if netlist.confidence < LOW_CONFIDENCE:
        warnings.append(
            f"The model's confidence in reading this image is low ({netlist.confidence:.0%}). Check the result against the original."
        )
    warnings.extend(netlist.notes)
    return ValidationReport(errors=errors, warnings=warnings)
