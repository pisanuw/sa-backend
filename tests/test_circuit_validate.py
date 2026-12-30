"""Circuit netlist validation (ported from the capstone's pytest suite)."""

import unittest
from backend.circuits.validate import normalize_netlist, validate_netlist
from tests import circuit_fixtures as fx
from tests.circuit_fixtures import make_netlist


class ValidateTests(unittest.TestCase):
    def test_valid_full_adder_has_no_errors(self):
        full_adder = fx.full_adder()
        assert validate_netlist(full_adder).errors == []


    def test_unknown_signal_is_an_error(self):
        n = make_netlist(["A", "B"], [("G1", "AND", ["A", "X"])], [("F", "G1")])
        assert any("'X'" in e for e in validate_netlist(n).errors)


    def test_wrong_arity_is_an_error(self):
        n = make_netlist(["A", "B"], [("G1", "NOT", ["A", "B"]), ("G2", "AND", ["A"])], [("F", "G1"), ("F2", "G2")])
        errors = validate_netlist(n).errors
        assert any("G1" in e and "exactly 1" in e for e in errors)
        assert any("G2" in e and "at least 2" in e for e in errors)


    def test_feedback_loop_is_an_error(self):
        n = make_netlist(["A"], [("G1", "AND", ["A", "G2"]), ("G2", "NOT", ["G1"])], [("Q", "G2")])
        assert any("Feedback loop" in e for e in validate_netlist(n).errors)


    def test_not_a_circuit(self):
        n = make_netlist([], [], [], is_logic_circuit=False)
        assert validate_netlist(n).errors == ["No logic gates or blocks were found in the image."]


    def test_missing_outputs_are_inferred(self):
        n = normalize_netlist(make_netlist(["A", "B"], [("G1", "NAND", ["A", "B"])], []))
        assert [(o.name, o.source) for o in n.outputs] == [("F", "NAND1")]
        assert validate_netlist(n).errors == []


    def test_low_confidence_and_unused_input_warn(self):
        n = make_netlist(["A", "B", "C"], [("G1", "OR", ["A", "B"])], [("F", "G1")], confidence=0.3)
        warnings = validate_netlist(n).warnings
        assert any("Input C" in w for w in warnings)
        assert any("confidence" in w for w in warnings)
