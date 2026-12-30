"""What kind of figure a picture shows, and the STEM image type it is stored as.

One list, used by slide detection (which finds figures on a slide) and by the single-image classifier
(which looks at one uploaded picture), so the two can't disagree about what the kinds are. The mix
follows what lecture slides actually hold: in a study of 795 lecture visuals (Turkarslan et al.,
ASSETS 2026) about half were diagrams, a fifth photographs, then composites, illustrations, data
visualizations, tables and infographics.

  circuit        a digital logic circuit
  flowchart      boxes and arrows showing steps, decisions or flow
  tree           a tree: one root, every other node has one parent
  bt             a binary tree: each node has at most two children
  ll             a linked list: nodes in a chain, each pointing to the next
  chart          a bar, line, pie, scatter or similar chart with axes or a legend
  table          rows and columns of values or text
  equation       a math equation or formula
  other_diagram  any other diagram with structure but no reader here (labelled anatomy or biology
                 diagram, state or block diagram, timing diagram, analog circuit, K-map, infographic)
  illustration   a drawing or painting, a labelled figure of a thing, a comic strip
  photograph     a photograph, micrograph, screenshot or video frame, or a grid of them
  decorative     a logo, headshot, border or other picture that carries no instructional content

A composite graphic (several connected parts that make one point) is one figure of whichever kind
fits, not several.

Only the first six have something that reads them into structure. Everything after them is stored as
a "described" image: a title, short alt text and long description. A decorative picture is stored the
same way but needs no description (see `needs_description`).
"""
from typing import Literal, get_args

from backend.image_types import CHART_TYPE, CIRCUIT_TYPE, DESCRIBED_TYPE

FigureKind = Literal[
    "circuit", "flowchart", "tree", "bt", "ll", "chart", "table", "equation",
    "other_diagram", "illustration", "photograph", "decorative",
]
FIGURE_KINDS = get_args(FigureKind)

# The flowchart_type a picture of this kind is saved under (backend.image_types has the shaped ones).
STORED_TYPE = {
    "circuit": CIRCUIT_TYPE,
    "flowchart": "flowchart",
    "tree": "tree",
    "bt": "bt",
    "ll": "ll",
    "chart": CHART_TYPE,
    "table": DESCRIBED_TYPE,
    "equation": DESCRIBED_TYPE,
    "other_diagram": DESCRIBED_TYPE,
    "illustration": DESCRIBED_TYPE,
    "photograph": DESCRIBED_TYPE,
    "decorative": DESCRIBED_TYPE,
}


def stored_type(kind: str) -> str:
    """The flowchart_type to save a picture of this kind as. Unknown kinds are described images, which
    also covers `describe_only`, the catch-all that older slide detections were saved with."""
    return STORED_TYPE.get(kind, DESCRIBED_TYPE)


def needs_description(kind: str) -> bool:
    """False for a decorative picture: it gets no alt text, so a screen reader skips it."""
    return kind != "decorative"
