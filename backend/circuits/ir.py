"""Validated netlist -> Circuit IR, the graph every view reads.

No model call: the model's only job is reading the image into a netlist. This
adds what the views need on top of it (one node per input, gate or block and
output, one edge per wire with its pin names, and positions from the shared layout).
"""

from backend.circuits import blocks
from backend.circuits.graph import feedback_edges
from backend.circuits.layout import Layout, layout_netlist
from backend.circuits.schemas import CircuitIR, IREdge, IRNode, Netlist


def output_node_id(name: str) -> str:
    # Output names can clash with input names or gate ids, so they get a prefix.
    return f"out:{name}"


def build_ir(netlist: Netlist, layout: Layout | None = None) -> CircuitIR:
    layout = layout or layout_netlist(netlist)
    out_level = layout.max_level + 1
    fb = feedback_edges(netlist)

    nodes = [
        IRNode(id=s, role="input", label=s, level=0, x=layout.x[0], y=layout.y[s]) for s in netlist.inputs
    ]
    for g in netlist.gates:
        block = blocks.is_block(g.type)
        nodes.append(
            IRNode(
                id=g.id,
                role="gate",
                label=g.id,
                gate_type=g.type,
                gate_label=g.label,
                type_name=blocks.sized_name(g),
                in_pins=blocks.pin_names(g) if block else [],
                out_pins=blocks.output_pins(g) if block else [],
                sequential=blocks.is_sequential(g.type),
                width=blocks.width_of(g),
                level=layout.levels[g.id],
                x=layout.x[layout.levels[g.id]],
                y=layout.y[g.id],
            )
        )
    nodes += [
        IRNode(
            id=output_node_id(o.name),
            role="output",
            label=o.name,
            level=out_level,
            x=layout.x_out,
            y=layout.y.get(blocks.split(o.source)[0], 0.0),
        )
        for o in netlist.outputs
    ]

    edges = []
    for g in netlist.gates:
        names = blocks.pin_names(g) if blocks.is_block(g.type) else [None] * len(g.inputs)
        for pin, src in enumerate(g.inputs):
            b, sp = blocks.split(src)
            edges.append(
                IREdge(
                    id=f"{src}->{g.id}.{pin}",
                    source=b,
                    target=g.id,
                    pin=pin,
                    pin_name=names[pin],
                    source_pin=sp,
                    feedback=(g.id, pin) in fb,
                )
            )
    for o in netlist.outputs:
        b, sp = blocks.split(o.source)
        edges.append(IREdge(id=f"{o.source}->{output_node_id(o.name)}", source=b, target=output_node_id(o.name), source_pin=sp))
    return CircuitIR(title=netlist.title, nodes=nodes, edges=edges)
