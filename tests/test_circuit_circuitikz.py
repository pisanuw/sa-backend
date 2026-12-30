"""CircuiTikZ output for circuits (ported from the capstone)."""

import unittest
import re

from backend.circuits.circuitikz import generate_circuitikz
from tests import circuit_fixtures as fx
from tests.circuit_fixtures import make_netlist


class CircuiTikzTests(unittest.TestCase):
    def test_document_is_standalone_circuitikz(self):
        half_adder = fx.half_adder()
        doc = generate_circuitikz(half_adder).document
        assert r"\documentclass[border=8pt]{standalone}" in doc
        assert r"\usepackage{circuitikz}" in doc
        assert doc.count(r"\begin{circuitikz}") == 1 and doc.count(r"\end{circuitikz}") == 1


    def test_every_gate_and_pin_is_emitted(self):
        full_adder = fx.full_adder()
        env = generate_circuitikz(full_adder).environment
        assert env.count("[xor port]") == 2 and env.count("[and port]") == 2 and env.count("[or port]") == 1
        # 10 gate pins -> 10 wires into gates
        assert len(re.findall(r"\(g\d+-b\d+\) -- \(g\d+\.in", env)) == 10
        assert "node[right=2pt] {$\\mathrm{Cout}$}" in env


    def test_columns_follow_signal_depth(self):
        full_adder = fx.full_adder()
        env = generate_circuitikz(full_adder).environment
        xs = {m[0]: float(m[1]) for m in re.findall(r"\((g\d)\) at \(([-\d.]+),", env)}
        # G1/G2 first column, G3/G4 second, G5 third
        assert xs["g0"] == xs["g1"] < xs["g2"] == xs["g3"] < xs["g4"]


    def test_multi_input_gates_and_inverters(self):
        n = make_netlist(["A", "B", "C"], [("G1", "NOT", ["A"]), ("G2", "NAND", ["G1", "B", "C"])], [("F", "G2")])
        env = generate_circuitikz(n).environment
        assert "nand port, number inputs=3" in env
        assert "(g0.in)" in env  # single-input ports use the plain `in` anchor
        assert "(g1.in 3)" in env


    def test_fanout_gets_junction_dots(self):
        half_adder = fx.half_adder()
        env = generate_circuitikz(half_adder).environment
        # A and B each feed two gates -> one dot each
        assert env.count(r"\node[circ]") == 2


    def test_special_characters_are_escaped(self):
        n = make_netlist(["A_1", "B&"], [("G#1", "OR", ["A_1", "B&"])], [("F", "G#1")], title="50% demo")
        env = generate_circuitikz(n).environment
        assert "{$A_{1}$}" in env
        assert r"\mathrm{B\&}" in env
        assert r"{G\#1}" in env
        assert r"50\% demo" in env


    def test_long_wires_go_around_parts(self):
        full_adder = fx.full_adder()
        # Cin feeds the second column; its straight run would cross G2, so it turns onto a track instead.
        env = generate_circuitikz(full_adder).environment
        assert "-t2s" in env and "\\draw (in2) -| (g2-b2)" not in env
