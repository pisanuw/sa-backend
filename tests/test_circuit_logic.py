"""Boolean expressions and truth tables for circuits (ported from the capstone)."""

import unittest
from backend.circuits.logic import analyze
from tests import circuit_fixtures as fx
from tests.circuit_fixtures import make_netlist


class LogicTests(unittest.TestCase):
    def test_half_adder_truth_table(self):
        half_adder = fx.half_adder()
        result = analyze(half_adder, max_inputs=6)
        assert result.truth_table.columns == ["A", "B", "S", "C"]
        assert result.truth_table.rows == [[0, 0, 0, 0], [0, 1, 1, 0], [1, 0, 1, 0], [1, 1, 0, 1]]


    def test_full_adder_matches_arithmetic(self):
        full_adder = fx.full_adder()
        table = analyze(full_adder, max_inputs=6).truth_table
        for a, b, cin, s, cout in table.rows:
            assert s + 2 * cout == a + b + cin


    def test_expressions_text_and_latex(self):
        full_adder = fx.full_adder()
        exprs = {e.name: e for e in analyze(full_adder, max_inputs=6).expressions}
        assert exprs["S"].text == "(A XOR B) XOR Cin"
        assert exprs["Cout"].text == "((A XOR B) AND Cin) OR (A AND B)"
        assert exprs["S"].latex == r"S = \left(A \oplus B\right) \oplus \mathrm{Cin}"


    def test_inverted_gates_use_overline(self):
        n = make_netlist(["A", "B"], [("G1", "NOT", ["A"]), ("G2", "NOR", ["G1", "B"])], [("F", "G2")])
        expr = analyze(n, max_inputs=6).expressions[0]
        assert expr.text == "NOT ((NOT A) OR B)"
        assert expr.latex == r"F = \overline{\overline{A} + B}"
        assert analyze(n, max_inputs=6).truth_table.rows == [[0, 0, 0], [0, 1, 0], [1, 0, 1], [1, 1, 0]]


    def test_buffer_is_transparent(self):
        n = make_netlist(["A", "B"], [("G1", "BUF", ["A"]), ("G2", "AND", ["G1", "B"])], [("F", "G2")])
        assert analyze(n, max_inputs=6).expressions[0].text == "A AND B"


    def test_large_circuits_skip_truth_table(self):
        n = make_netlist(list("ABCDEFG"), [("G1", "AND", list("ABCDEFG"))], [("F", "G1")])
        result = analyze(n, max_inputs=6)
        assert result.truth_table is None
        assert "7 inputs" in result.truth_table_omitted_reason
