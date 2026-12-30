"""Small circuits shared by the circuit tests."""

from backend.circuits.schemas import Gate, Netlist, Output


def make_netlist(inputs, gates, outputs, **kwargs) -> Netlist:
    return Netlist(
        is_logic_circuit=kwargs.pop("is_logic_circuit", True),
        inputs=inputs,
        gates=[Gate(id=gid, type=t, inputs=ins) for gid, t, ins in gates],
        outputs=[Output(name=n, source=s) for n, s in outputs],
        source_style="printed",
        confidence=kwargs.pop("confidence", 0.95),
        notes=kwargs.pop("notes", []),
        **kwargs,
    )


def half_adder() -> Netlist:
    return make_netlist(["A", "B"], [("G1", "XOR", ["A", "B"]), ("G2", "AND", ["A", "B"])], [("S", "G1"), ("C", "G2")])


def full_adder() -> Netlist:
    return make_netlist(
        ["A", "B", "Cin"],
        [
            ("G1", "XOR", ["A", "B"]),
            ("G2", "AND", ["A", "B"]),
            ("G3", "XOR", ["G1", "Cin"]),
            ("G4", "AND", ["G1", "Cin"]),
            ("G5", "OR", ["G4", "G2"]),
        ],
        [("S", "G3"), ("Cout", "G5")],
    )
