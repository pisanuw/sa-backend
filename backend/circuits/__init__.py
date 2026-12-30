"""Logic circuits as a STEM image type.

Ported from the CSE 482 capstone (Circuit Access). An image of a digital logic circuit is read into
a netlist by a vision model (`extract`), checked (`validate`), turned into one graph (`ir`), and every
view is built from that in code: Boolean expressions and truth, state and timing tables (`logic`), a
tactile schematic with its key (`tactile`), CircuiTikZ source (`circuitikz`) with an optional
rendered preview (`render`), and a long description (`describe`). `storage` defines how a circuit
is kept in a `flowchart` row's json_data.
"""
