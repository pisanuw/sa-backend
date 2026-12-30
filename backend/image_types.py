"""The kinds of STEM image whose `json_data` has a fixed shape of its own.

Everything else (flowchart, tree, binary tree, linked list, array, 2D array) keeps the flowchart-style
nodes and edges the editors write. These three are checked on save by their own validators, and a row
can't be changed between them or into an ordinary type, because the stored JSON would no longer match.

  circuit    a netlist, checked and rebuilt by backend.circuits.storage
  chart      {"dataset", "config", "spec"?}, checked by backend.chart_validation
  described  no structure at all: only the title, short alt text and long description
"""
CIRCUIT_TYPE = "circuit"
CHART_TYPE = "chart"
DESCRIBED_TYPE = "described"

FIXED_SHAPE_TYPES = frozenset({CIRCUIT_TYPE, CHART_TYPE, DESCRIBED_TYPE})
MAX_TYPE_LENGTH = 16  # the width of flowcharts.flowchart_type
