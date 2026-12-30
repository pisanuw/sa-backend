"""Netlist + exact logic -> accessible description.

The model writes the prose, but it only sees facts computed in code. If the
call fails, a plain template description is used so the user still gets one.
"""

from backend.circuits import blocks
from backend.circuits.graph import base, fanout, feedback_edges, gate_levels
from backend.circuits.prompts import load_prompt
from backend.circuits.model import Provider, ProviderError
from backend.circuits.schemas import Description, LogicAnalysis, Netlist


def build_context(netlist: Netlist, logic: LogicAnalysis) -> str:
    parts = ["Netlist (JSON):", netlist.model_dump_json(indent=2), "", "Boolean expressions (exact):"]
    parts += [f"  {e.name} = {e.text}" for e in logic.expressions]

    counts = fanout(netlist)
    split = [f"{s} drives {c} places" for s, c in counts.items() if c > 1]
    if split:
        parts += ["", "Signals that fan out: " + "; ".join(split)]

    levels = gate_levels(netlist)
    parts += ["", f"Number of gate stages from inputs to outputs: {max(levels.values())}"]

    named = [g for g in netlist.gates if blocks.is_block(g.type)]
    if named:
        parts += ["", "Blocks (pins top to bottom, exact):"]
        for g in named:
            pins = ", ".join(f"{p} from {s}" for p, s in zip(blocks.pin_names(g), g.inputs))
            parts.append(f"  {g.id} is a {blocks.sized_name(g)}; {pins}; outputs {', '.join(blocks.output_pins(g))}")
    fb = feedback_edges(netlist)
    if fb:
        by_id = {g.id: g for g in netlist.gates}
        parts += ["", "Feedback wires (into a state element from later in the circuit): "
                  + "; ".join(f"{by_id[gid].inputs[i]} into {gid}" for gid, i in sorted(fb))]
    if logic.sequential:
        parts += ["", "The circuit has state (it is sequential). Next state after each clock edge (exact):"]
        parts += [f"  {e.name} = {e.text}" for e in logic.next_state]
    if logic.timing:
        t = logic.timing
        parts += ["", f"Timing run from reset (exact). {t.note}", "  " + " ".join(t.columns)]
        parts += ["  " + " ".join(str(v) for v in row) for row in t.rows]

    if logic.truth_table:
        t = logic.truth_table
        title = "State table" if logic.sequential else "Truth table"
        parts += ["", f"{title} (exact):", "  " + " ".join(t.columns)]
        parts += ["  " + " ".join(str(v) for v in row) for row in t.rows]
    elif logic.truth_table_omitted_reason:
        parts += ["", logic.truth_table_omitted_reason]

    return "\n".join(parts)


def _article(word: str) -> str:
    return "an" if word[:1].upper() in "AEIOU" or word[:2] in ("SR", "XO", "XN") else "a"


def _kind(g) -> str:
    """'an AND gate', 'a 4-to-1 multiplexer', 'a 3-bit counter'."""
    if blocks.is_block(g.type):
        name = blocks.sized_name(g)
        return f"{_article(name)} {name}"
    return f"{_article(g.type)} {g.type} gate"


def _feeds(netlist: Netlist, gid: str) -> list[str]:
    feeds = [o.name for o in netlist.outputs if base(o.source) == gid]
    feeds += [h.id for h in netlist.gates if any(base(s) == gid for s in h.inputs)]
    return list(dict.fromkeys(feeds))


def _takes(g) -> str:
    if blocks.is_block(g.type):
        return ", ".join(f"{s} on {p}" for p, s in zip(blocks.pin_names(g), g.inputs))
    return ", ".join(g.inputs)


def template_description(netlist: Netlist, logic: LogicAnalysis) -> Description:
    levels = gate_levels(netlist)
    stages = max(levels.values())
    counts = fanout(netlist)
    kinds = sorted({blocks.type_name(g.type) if blocks.is_block(g.type) else g.type for g in netlist.gates})
    title = netlist.title or "This logic circuit"
    exprs = "; ".join(f"{e.name} equals {e.text}" for e in logic.expressions)
    nexts = "; ".join(f"{e.name[:-1]} becomes {e.text}" for e in logic.next_state)
    n_parts = len(netlist.gates)
    part_word = "parts" if any(blocks.is_block(g.type) for g in netlist.gates) else "gates"
    if n_parts == 1:
        part_word = part_word[:-1]

    components = []
    for g in netlist.gates:
        feeds = _feeds(netlist, g.id)
        components.append(f"{g.id} is {_kind(g)} taking {_takes(g)}" + (f" and feeding {', '.join(feeds)}." if feeds else "."))

    traversal = []
    for level in range(1, stages + 1):
        here = [g for g in netlist.gates if levels[g.id] == level]
        traversal.append(f"Stage {level}: " + "; ".join(
            f"{g.id} ({blocks.type_name(g.type) if blocks.is_block(g.type) else g.type}) takes {_takes(g)}" for g in here) + ".")
    traversal.append("Outputs: " + "; ".join(f"{o.name} comes from {o.source}" for o in netlist.outputs) + ".")
    fb = feedback_edges(netlist)
    if fb:
        by_id = {g.id: g for g in netlist.gates}
        traversal.append("Feedback: " + "; ".join(f"{by_id[gid].inputs[i]} loops back into {gid}" for gid, i in sorted(fb)) + ".")
    if logic.timing:
        t = logic.timing
        outs = [k for k, grp in enumerate(t.groups) if grp == "output"]
        seq = "; ".join(f"{t.columns[k]}: {', '.join(str(r[k]) for r in t.rows)}" for k in outs)
        traversal.append(f"Clock by clock from reset ({t.note.rstrip('.')}): {seq}.")

    fanned = [s for s in netlist.inputs if counts.get(s, 0) > 1]
    structure = (
        f"Inputs {', '.join(netlist.inputs)} enter on the left. The signals pass through {n_parts} "
        f"{part_word} arranged in {stages} stage{'s' if stages != 1 else ''}, "
        f"and the output{'s' if len(netlist.outputs) != 1 else ''} {', '.join(o.name for o in netlist.outputs)} "
        f"{'leave' if len(netlist.outputs) != 1 else 'leaves'} on the right."
    )
    if fanned:
        structure += f" Input{'s' if len(fanned) != 1 else ''} {', '.join(fanned)} branch to more than one place."
    if fb:
        structure += " Feedback wires run from later parts back into the state elements, so the circuit remembers its state between clock edges."

    purpose = f"The circuit computes {exprs}."
    if logic.sequential:
        purpose = f"The circuit holds state. On each clock edge {nexts}. Its outputs are {exprs}."
    takeaway = (f"On each clock edge {nexts}." if logic.sequential and nexts
                else (f"{exprs[0].upper() + exprs[1:]}." if exprs else ""))

    return Description(
        summary=f"{title} has {len(netlist.inputs)} input{'s' if len(netlist.inputs) != 1 else ''}, {n_parts} {part_word} "
        f"({', '.join(kinds)}) and {len(netlist.outputs)} output{'s' if len(netlist.outputs) != 1 else ''}. {exprs}."
        + (f" Next state: {nexts}." if nexts else ""),
        purpose=purpose,
        structure=structure,
        key_components=" ".join(components),
        traversal=" ".join(traversal),
        main_takeaway=takeaway,
        short_alt=short_alt(netlist, logic),
    )


def short_alt(netlist: Netlist, logic: LogicAnalysis) -> str:
    """Alt text built from the exact expressions, used when the model is unavailable."""
    name = netlist.title or "Logic circuit"
    outputs = "; ".join(f"{e.name} = {e.text}" for e in logic.expressions)
    alt = f"{name} with inputs {', '.join(netlist.inputs)}: {outputs}."
    if logic.next_state:
        alt += " On each clock edge: " + "; ".join(f"{e.name[:-1]} becomes {e.text}" for e in logic.next_state) + "."
    return alt


def describe_circuit(provider: Provider, netlist: Netlist, logic: LogicAnalysis) -> tuple[Description, bool]:
    """Returns the description and whether the template fallback was used."""
    try:
        return provider.describe(load_prompt("describe"), build_context(netlist, logic)), False
    except ProviderError:
        return template_description(netlist, logic), True
