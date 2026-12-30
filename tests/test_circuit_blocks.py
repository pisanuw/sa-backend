"""Blocks: multiplexers, decoders, adders, flip-flops, registers, counters and shift registers."""

import unittest
from backend.circuits.circuitikz import generate_circuitikz
from backend.circuits.ir import build_ir
from backend.circuits.logic import analyze
from backend.circuits.pipeline import rerender
from backend.circuits.tactile import generate_tactile
from backend.circuits.validate import normalize_netlist, validate_netlist
from backend.circuits.model import MockProvider
from backend.circuits.schemas import Gate, Netlist, Output


def net(inputs, gates, outputs, title=None):
    return Netlist(
        is_logic_circuit=True,
        title=title,
        inputs=inputs,
        gates=[Gate(**g) for g in gates],
        outputs=[Output(name=n, source=s) for n, s in outputs],
        source_style="printed",
        confidence=1.0,
        notes=[],
    )


def mux_circuit():
    return net(["A", "B", "S"], [{"id": "MUX1", "type": "MUX", "inputs": ["A", "B", "S"]}], [("Y", "MUX1")], "2-to-1 mux")


def toggle_circuit():
    # D flip-flop whose inverted output feeds its own D input: divides the clock by two.
    return net(
        ["CLK"],
        [{"id": "DFF1", "type": "DFF", "inputs": ["DFF1.QN", "CLK"], "pins": ["D", "CLK"]}],
        [("Q", "DFF1")],
        "Toggle flip-flop",
    )


def counter_from_gates():
    # 2-bit synchronous counter: T flip-flops, the second toggles when the first is 1.
    return net(
        ["CLK", "EN"],
        [
            {"id": "TFF1", "type": "TFF", "inputs": ["EN", "CLK"]},
            {"id": "AND1", "type": "AND", "inputs": ["EN", "TFF1"]},
            {"id": "TFF2", "type": "TFF", "inputs": ["AND1", "CLK"]},
        ],
        [("Q0", "TFF1"), ("Q1", "TFF2")],
        "2-bit counter",
    )


def check(n):
    n = normalize_netlist(n)
    report = validate_netlist(n)
    assert report.errors == [], report.errors
    return n, report


class BlockTests(unittest.TestCase):
    def test_mux_truth_table_and_expression(self):
        n, _ = check(mux_circuit())
        logic = analyze(n, 6)
        assert logic.expressions[0].text == "(NOT S AND A) OR (S AND B)"
        rows = {tuple(r[:3]): r[3] for r in logic.truth_table.rows}
        assert rows[(1, 0, 0)] == 1 and rows[(0, 1, 1)] == 1 and rows[(1, 0, 1)] == 0
        ir = build_ir(n)
        mux = next(x for x in ir.nodes if x.id == "MUX1")
        assert mux.type_name == "2-to-1 multiplexer" and mux.in_pins == ["D0", "D1", "S0"]
        assert [e.pin_name for e in ir.edges if e.target == "MUX1"] == ["D0", "D1", "S0"]


    def test_decoder_outputs_by_pin(self):
        n, _ = check(net(["A", "B"], [{"id": "DEC1", "type": "DECODER", "inputs": ["A", "B"]}],
                         [("Y0", "DEC1"), ("Y3", "DEC1.Y3")]))
        t = analyze(n, 6).truth_table
        assert [r[2:] for r in t.rows] == [[1, 0], [0, 0], [0, 0], [0, 1]]  # A is S0 (low bit): AB=11 -> Y3


    def test_feedback_through_flip_flop_is_allowed_and_toggles(self):
        n, _ = check(toggle_circuit())
        logic = analyze(n, 6)
        assert logic.sequential and logic.state_names == ["DFF1"]
        assert logic.next_state[0].text == "NOT DFF1"
        assert [r[-1] for r in logic.timing.rows] == [0, 1, 0, 1, 0, 1, 0, 1]
        ir = build_ir(n)
        assert any(e.feedback and e.source_pin == "QN" for e in ir.edges)


    def test_loop_without_state_is_still_an_error(self):
        n = net(["A"], [{"id": "AND1", "type": "AND", "inputs": ["A", "NOT1"]}, {"id": "NOT1", "type": "NOT", "inputs": ["AND1"]}], [("Q", "NOT1")])
        assert any("SRLATCH" in e for e in validate_netlist(normalize_netlist(n)).errors)


    def test_counter_from_t_flip_flops_counts(self):
        n, _ = check(counter_from_gates())
        logic = analyze(n, 6)
        t = logic.timing
        q = [(r[t.columns.index("Q1")] << 1) | r[t.columns.index("Q0")] for r in t.rows]
        assert q == [0, 1, 2, 3, 0, 1, 2, 3]
        assert "EN" in t.note  # held at 1
        assert logic.truth_table.columns == ["EN", "TFF1", "TFF2", "TFF1+", "TFF2+", "Q0", "Q1"]


    def test_counter_and_shift_register_blocks(self):
        n, _ = check(net(["CLK", "RST"], [{"id": "COUNTER1", "type": "COUNTER", "inputs": ["CLK", "RST"], "pins": ["CLK", "RST"], "width": 3}],
                         [("Q", "COUNTER1"), ("TC", "COUNTER1.TC")]))
        t = analyze(n, 6).timing
        assert [r[t.columns.index("Q")] for r in t.rows] == [0, 1, 2, 3, 4, 5, 6, 7]
        assert [r[t.columns.index("TC")] for r in t.rows][-1] == 1

        n, _ = check(net(["SIN", "CLK"], [{"id": "SHIFTREG1", "type": "SHIFTREG", "inputs": ["SIN", "CLK"], "width": 4}],
                         [("Q", "SHIFTREG1"), ("OUT", "SHIFTREG1.SOUT")]))
        assert analyze(n, 6).timing.rows[-1][2] > 0


    def test_adders(self):
        n, _ = check(net(["A", "B", "C"], [{"id": "FULLADDER1", "type": "FULLADDER", "inputs": ["A", "B", "C"]}],
                         [("S", "FULLADDER1"), ("CO", "FULLADDER1.COUT")]))
        for a, b, c, s, co in analyze(n, 6).truth_table.rows:
            assert a + b + c == s + 2 * co
        n, _ = check(net(["A", "B"], [{"id": "ADDER1", "type": "ADDER", "inputs": ["A", "B"], "width": 2}], [("S", "ADDER1"), ("C", "ADDER1.COUT")]))
        for a, b, s, c in analyze(n, 6).truth_table.rows:
            assert a + b == s + 4 * c


    def test_bad_pins_are_reported(self):
        n = net(["A", "CLK"], [{"id": "DFF1", "type": "DFF", "inputs": ["A", "CLK"], "pins": ["X", "CLK"]}], [("Q", "DFF1")])
        errs = validate_netlist(normalize_netlist(n)).errors
        assert any("no pin X" in e for e in errs) and any("nothing is connected to D" in e for e in errs)
        n = net(["A"], [{"id": "MUX1", "type": "MUX", "inputs": ["A", "A"]}], [("Y", "MUX1")])
        assert any("expected data inputs" in e for e in validate_netlist(normalize_netlist(n)).errors)
        n = net(["A"], [{"id": "AND1", "type": "AND", "inputs": ["A", "DFF9.QN"]}], [("Y", "AND1")])
        assert any("DFF9.QN" in e for e in validate_netlist(normalize_netlist(n)).errors)


    def test_q_reference_is_canonical_and_renames_follow(self):
        n = net(["CLK"], [{"id": "FF", "type": "DFF", "inputs": ["ff.qn", "CLK"]}], [("Q", "FF.Q")])
        n = normalize_netlist(n)
        assert n.gates[0].id == "DFF1" and n.gates[0].inputs[0] == "DFF1.QN" and n.outputs[0].source == "DFF1"


    def test_every_view_builds_for_blocks(self):
        for make in (mux_circuit, toggle_circuit, counter_from_gates):
            n, report = check(make())
            result = rerender(n, report, MockProvider(), "json")
            assert result.description.summary
            env = result.latex.environment
            assert env.count(r"\begin{circuitikz}") == 1
            t = result.tactile
            assert t.schematic_svg, (make.__name__, t.violations)
            assert t.key_svg


    def test_circuitikz_draws_blocks_and_feedback(self):
        n, _ = check(toggle_circuit())
        env = generate_circuitikz(n).environment
        assert "DFF" in env and "minimum width" in env
        assert "(fb0)" in env  # feedback wire routed below the circuit
        assert r"$\overline{Q}$" in env
