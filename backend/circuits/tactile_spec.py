"""Every number the tactile generator uses, with where it comes from.

Source of the rules: Race, Guimaraes, Hurst, Igoe, Lin, "Designing Tactile
Schematics" (tactileschematics.com), called "the guide" below, plus the IEEE
Spectrum coverage of the paper ("the paper"). Constants marked OURS are not in the
guide: they are choices this app made (listed as extensions in the response).
All lengths are in points (1 pt = 1 SVG user unit, 72 pt = 1 in).
"""

IN = 72.0  # points per inch
MM = IN / 25.4  # points per millimetre

# --- Medium: Swell Touch Paper, 8.5 x 11 in, landscape (guide: Medium) -------
PAGE_W = 11 * IN  # 792
PAGE_H = 8.5 * IN  # 612
SVG_WIDTH = "11in"
SVG_HEIGHT = "8.5in"
SVG_VIEWBOX = "0 0 792 612"
PAGE_AREA = PAGE_W * PAGE_H
PAGE_MARGIN = 0.5 * IN  # OURS: nothing within 0.5 in of the paper edge (printers/embossers need a margin)

# --- Colours (guide: Colors) -------------------------------------------------
COLOR_RAISED = "#000000"  # raises on swell paper: all lines, braille, outlines
COLOR_PRINT = "#532e85"  # print text labels; stays flat
ALLOWED_COLORS = {COLOR_RAISED, COLOR_PRINT, "none"}

# --- Style 1 Labeling: braille -----------------------------------------------
# The guide sets braille in the Apple Braille font at 24-29 pt. A server has no such font, so the
# braille is drawn as dots instead, at the NLS Specification 800 sizes the StemAccess frontend also
# uses (src/braille/tactileLayout.ts, BRAILLE_MM). OURS.
BRAILLE_DOT_D = 1.5 * MM  # dot diameter
BRAILLE_DOT_SPACING = 2.5 * MM  # centre to centre within a cell
BRAILLE_CELL_SPACING = 6.2 * MM  # cell to cell (the advance used for layout)
BRAILLE_CELL_H = 2 * BRAILLE_DOT_SPACING + BRAILLE_DOT_D  # 6.5 mm: top of dot 1 to bottom of dot 3
BRAILLE_PT = 24.0  # nominal size kept on braille records; drawing uses the dot sizes above
BRAILLE_INK_ABOVE = BRAILLE_CELL_H  # the bottom of the lowest dots sits on the baseline
BRAILLE_INK_BELOW = 0.0

# --- Style 1 Labeling: print text --------------------------------------------
PRINT_FONT = "Helvetica, Arial, sans-serif"
PRINT_MIN_PT = 14.0
PRINT_MAX_PT = 21.0
PRINT_LEADING_MIN_PT = 17.0
PRINT_LEADING_MAX_PT = 25.0
PRINT_PT = 14.0  # OURS: the smallest allowed size
PRINT_LEADING_PT = 17.0
PRINT_ADVANCE_EM = 0.6  # OURS: conservative average advance for sans-serif print (real is ~0.5-0.55)
PRINT_ASCENT_EM = 0.8  # OURS: ink above baseline
PRINT_DESCENT_EM = 0.2  # OURS: ink below baseline
TITLE_PRINT_PT = 21.0  # OURS: titles use the largest print size

# --- Style 1 / Style 3: label distance and leader lines ----------------------
LABEL_DISTANCE = 0.25 * IN  # Style 1 Labeling: label sits 0.25 in from the element
LABEL_DISTANCE_TOL = 0.75  # OURS: rounding slack when checking distances
LEADER_STROKE = 2.0  # Style 1: leader line 2 pt stroke, dotted, straight, no arrows
LEADER_DASH = "2 5"  # OURS: dash pattern for "dotted" (2 pt dot, 5 pt gap)

# --- Orientation mark (guide: Orientation) ------------------------------------
MARK_STROKE = 4.0
MARK_LENGTHS = (0.35 * IN, 0.7 * IN, 1.0 * IN)  # top, middle, bottom lines
MARK_LINE_GAP = 0.1 * IN  # between lines
MARK_ROTATION_DEG = -45.0  # SVG rotate(): negative = counter-clockwise by 45 degrees
MARK_CENTER = (PAGE_W - PAGE_MARGIN - 36.0, PAGE_MARGIN + 36.0)  # OURS: upper right corner, inside the margin

# --- Style 3 Negative space (breathing room) ----------------------------------
BREATHING_ROOM = 0.25 * IN  # at least 0.25 in around every component
SUBELEMENT_GAP = 6 * MM  # paper: at least 6 mm between subelements of one symbol
LABEL_AREA_MAX_FRACTION = 0.20  # Workflow: labels over 20% of the page go to a key
KEY_LABEL_COUNT = 3  # Workflow 4: more than 3 labels or abbreviations -> use a key (we always make the key page, see extensions)

# --- Line weights (guide: Line weights) ---------------------------------------
WIRE_STROKE = 2.0  # connection lines, solid
IC_OUTLINE_STROKE = 8.0  # outlines of microcontrollers / ICs; OURS: also gate outlines
ALLOWED_STROKES = {WIRE_STROKE, IC_OUTLINE_STROKE, MARK_STROKE, LEADER_STROKE}

# --- Connection point (guide: Connection points) --------------------------------
JUNCTION_SIZE = 0.14 * IN  # 0.14 x 0.14 in; filled black dot where a wire fans out
BUBBLE_DIAMETER = 0.25 * IN  # OURS: hollow inversion bubble, larger than the 0.14 in minimum

# --- Logic gates: our extensions (not in the guide) ----------------------------
GATE_W_MIN = 1.0 * IN  # target 1.0 x 0.75 in
GATE_H_MIN = 0.75 * IN
GATE_PAD = 0.25 * IN  # braille inside the box keeps 0.25 in clear of the inner edge of the outline
PIN_SPACING = BREATHING_ROOM + WIRE_STROKE  # pin centre-to-centre: lines 0.25 in apart edge to edge
PIN_END_MARGIN = 10.0  # OURS: first/last pin this far from the box top/bottom edge
TERMINAL_LEN = 0.5 * IN  # OURS: input/output terminal line length
LANE_SPACING = PIN_SPACING  # OURS: vertical wire lanes and horizontal tracks sit this far apart
GATE_BRAILLE = {
    "AND": "and", "OR": "or", "XOR": "xor", "NAND": "nand",
    "NOR": "nor", "XNOR": "xnor", "NOT": "not", "BUF": "buf",
}
INVERTING = {"NOT", "NAND", "NOR", "XNOR"}
CLOCK_NOTCH_W = 0.25 * IN  # OURS: clock triangle depth into the block
CLOCK_NOTCH_H = 0.35 * IN  # OURS: clock triangle height (larger than the 0.25 in breathing room so it reads as a shape)

# --- Page furniture ------------------------------------------------------------
SCHEMATIC_TOP = 122.0  # OURS: below the title block and the orientation mark
SCHEMATIC_BOTTOM = PAGE_H - PAGE_MARGIN
SCHEMATIC_LEFT = PAGE_MARGIN
SCHEMATIC_RIGHT = PAGE_W - PAGE_MARGIN
DEFAULT_TITLE = "logic circuit"  # IR title missing -> this
KEY_ROW_GAP = 12.0  # OURS: space between key entries
