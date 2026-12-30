"""Tactile output for circuits: braille drawn as dots, and braille that matches liblouis.

    .venv/bin/python -m unittest tests.test_circuit_tactile -v
"""

import json
import re
import unittest
from pathlib import Path

from backend.circuits import tactile_spec as sp
from backend.circuits.braille import to_braille_notes
from backend.circuits.ir import build_ir
from backend.circuits.logic import analyze
from backend.circuits.tactile import braille_w, generate_tactile
from tests import circuit_fixtures as fx

# Unicode braille (U+2800 + dot mask) -> North American ASCII braille, as liblouis prints it.
_ASCII = " A1B'K2L@CIF/MSP\"E3H9O6R^DJG>NTQ,*5<-U8V.%[$+X!&;:4\\0Z7(_?W]#Y)="

# The tactile braille spells these as words on purpose: in a Boolean expression "·" means AND and
# "→" reads as "to", which are clearer to a reader than UEB's symbols for them.
_SPELLED_ON_PURPOSE = {"· middle", "3 → 4"}

FIXTURES = Path(__file__).parent / "fixtures" / "liblouis-ueb-g1.json"


def to_ascii(braille: str) -> str:
    return "".join(_ASCII[ord(c) - 0x2800] for c in braille).lower()


class BrailleParityTests(unittest.TestCase):
    """The frontend's UEB translator is tested against liblouis (src/braille/fixtures). The tactile
    braille is lowercase only (the guide's rule), so it is compared on the lowercase cases."""

    def test_lowercase_cases_match_liblouis(self):
        cases = json.loads(FIXTURES.read_text(encoding="utf-8"))["cases"]
        compared = 0
        for case in cases:
            text = case["input"]
            if text != text.lower() or text in _SPELLED_ON_PURPOSE:
                continue
            braille, dropped = to_braille_notes(text)
            if dropped:
                continue  # characters the tactile braille has no cell for
            compared += 1
            with self.subTest(text=text):
                self.assertEqual(to_ascii(braille), case["liblouis"].lower())
        self.assertGreaterEqual(compared, 20)

    def test_capitals_are_dropped_not_signed(self):
        self.assertEqual(to_braille_notes("CLK")[0], to_braille_notes("clk")[0])


class DotsTests(unittest.TestCase):
    def setUp(self):
        n = fx.full_adder()
        self.result = generate_tactile(build_ir(n), analyze(n, 6))

    def test_compliant_and_drawn_without_fonts(self):
        self.assertEqual(self.result.violations, [])
        for svg in (self.result.schematic_svg, self.result.key_svg):
            self.assertNotIn("Apple Braille", svg)
            self.assertIn('data-braille="', svg)

    def test_dots_use_nls_sizes(self):
        radii = {float(r) for r in re.findall(r'<circle cx="[\d.]+" cy="[\d.]+" r="([\d.]+)"/>', self.result.schematic_svg)}
        self.assertIn(round(sp.BRAILLE_DOT_D / 2, 2), radii)

    def test_every_dot_matches_its_cell(self):
        group = re.search(r'<g fill="#000000" data-braille="([^"]+)">(.*?)</g>', self.result.schematic_svg)
        text, body = group.group(1), group.group(2)
        dots = sum(bin(ord(c) - 0x2800).count("1") for c in text)
        self.assertEqual(body.count("<circle"), dots)

    def test_width_matches_frontend_formula(self):
        # brailleWidth in src/braille/tactileLayout.ts: (cells - 1) * 6.2 + 2.5 + 1.5 mm
        self.assertAlmostEqual(braille_w("⠁⠃⠉") / sp.MM, 2 * 6.2 + 2.5 + 1.5, places=6)
        self.assertEqual(braille_w(""), 0.0)


if __name__ == "__main__":
    unittest.main()


class KeyTextTests(unittest.TestCase):
    def test_key_rows_are_returned_as_text(self):
        n = fx.full_adder()
        result = generate_tactile(build_ir(n), analyze(n, 6))
        self.assertEqual(result.key[:3], ["Input A", "Input B", "Input Cin"])
        self.assertIn("S = (A XOR B) XOR Cin", result.key)
        self.assertTrue(any(row.startswith("G1: XOR of") for row in result.key))

    def test_older_saved_results_without_key_still_load(self):
        from backend.circuits.schemas import TactileResult

        r = TactileResult.model_validate({"schematic_svg": None, "key_svg": None, "violations": [], "extensions": []})
        self.assertEqual(r.key, [])

    def test_an_unexpected_error_is_logged_not_shown(self):
        from unittest import mock

        n = fx.half_adder()
        with mock.patch("backend.circuits.tactile._generate", side_effect=ValueError("internal detail")), \
                self.assertLogs("backend.circuits.tactile", level="ERROR"):
            result = generate_tactile(build_ir(n), analyze(n, 6))
        self.assertIsNone(result.schematic_svg)
        self.assertEqual(result.violations, ["The tactile graphic could not be generated for this circuit."])
