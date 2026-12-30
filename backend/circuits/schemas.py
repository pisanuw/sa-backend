"""Data models for circuits: what the model fills in, and what the pipeline produces.

`Netlist` and `Description` double as the structured-output schemas the model
must fill in, so their field descriptions are part of the prompt.
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from backend.figure_kinds import FigureKind

GateType = Literal[
    "AND", "OR", "NOT", "NAND", "NOR", "XOR", "XNOR", "BUF",
    # Blocks (see backend/circuits/blocks.py)
    "MUX", "DEMUX", "DECODER", "ENCODER", "HALFADDER", "FULLADDER", "ADDER",
    "DFF", "JKFF", "TFF", "SRLATCH", "DLATCH", "REG", "COUNTER", "SHIFTREG",
]


# --- Model outputs -----------------------------------------------------------


class Gate(BaseModel):
    id: str = Field(
        description=(
            "Unique id: the type plus a number counting parts of that type, such as AND1, AND2, OR1, MUX1, DFF1. "
            "Number each type left to right, then top to bottom."
        )
    )
    type: GateType
    inputs: list[str] = Field(
        description=(
            "Signals feeding this part, one per input pin. Basic gates: top to bottom as drawn. Blocks: in the order "
            "of `pins`. Each entry is a circuit input name, the id of the part whose (first) output drives the pin, "
            "or id.PIN for another output of a block, e.g. DFF1.QN or DEC1.Y2."
        )
    )
    pins: list[str] | None = Field(
        default=None,
        description=(
            "Blocks only: the pin name of each entry of `inputs`, e.g. MUX [D0, D1, S0], DFF [D, CLK], JKFF [J, K, CLK], "
            "COUNTER [CLK, EN, RST]. Null for basic gates."
        ),
    )
    width: int | None = Field(
        default=None, description="Blocks only: bit width of a register, counter, shift register or adder. Null means 1."
    )
    label: str | None = Field(default=None, description="Text written next to this part in the image, or null.")


class Output(BaseModel):
    name: str = Field(description="Output label from the image (e.g. F, Q, S, Cout). Use F, F2, ... if unlabeled.")
    source: str = Field(
        description="Id of the part that drives this output (id.PIN for another block output, e.g. DFF1.QN), or a circuit input name."
    )


class Netlist(BaseModel):
    is_logic_circuit: bool = Field(
        description="False if the image does not contain a digital logic circuit (gates, multiplexers, flip-flops, registers...)."
    )
    title: str | None = Field(default=None, description="Title or caption shown with the circuit, or null.")
    inputs: list[str] = Field(description="Circuit input names, ordered top to bottom. Use A, B, C, ... if unlabeled.")
    gates: list[Gate]
    outputs: list[Output]
    source_style: Literal["printed", "hand_drawn", "slide_photo", "unknown"]
    confidence: float = Field(description="Overall confidence in this extraction, from 0 to 1.")
    notes: list[str] = Field(
        description="Anything ambiguous or hard to read, e.g. 'wire into OR2 lower pin is faint'. Empty if none."
    )


class Description(BaseModel):
    summary: str = Field(description="Two or three sentences: what the circuit is and what it computes.")
    purpose: str = Field(description="What the circuit is for, or the function it implements.")
    structure: str = Field(description="Overall layout: inputs on the left, how many stages of gates, outputs on the right.")
    key_components: str = Field(description="Each gate by id and type, with what feeds it and what it feeds.")
    traversal: str = Field(description="How to follow the signal from the inputs, gate by gate, to each output.")
    main_takeaway: str = Field(description="The Boolean behaviour in plain words, the one thing to remember.")
    short_alt: str = Field(
        description=(
            "Alt text for the diagram image: one or two sentences, under 150 characters, naming the circuit "
            "and what each output computes. Plain words, no 'image of'."
        )
    )


# --- Pipeline results --------------------------------------------------------


class ValidationReport(BaseModel):
    errors: list[str] = []
    warnings: list[str] = []


class OutputExpression(BaseModel):
    name: str
    text: str
    latex: str


class TruthTable(BaseModel):
    columns: list[str]
    input_count: int
    rows: list[list[int]]


class TimingDiagram(BaseModel):
    """Values cycle by cycle from the reset state, for circuits with state elements."""

    columns: list[str]  # "Cycle", inputs, state, outputs
    groups: list[str]  # per column: cycle | input | state | output
    rows: list[list[int]]
    note: str


class LogicAnalysis(BaseModel):
    expressions: list[OutputExpression]
    truth_table: TruthTable | None
    truth_table_omitted_reason: str | None = None
    sequential: bool = False
    next_state: list[OutputExpression] = []  # one per state element: what it holds after the next clock edge
    state_names: list[str] = []  # state element ids, in table order
    timing: TimingDiagram | None = None


class LatexResult(BaseModel):
    document: str
    environment: str


class RenderResult(BaseModel):
    available: bool
    engine: str | None = None
    svg_base64: str | None = None
    pdf_base64: str | None = None
    png_base64: str | None = None  # picture of the PDF, for pages that cannot show PDFs inline (no SVG converter)
    error: str | None = None


class IRNode(BaseModel):
    id: str
    role: Literal["input", "gate", "output"]
    label: str  # what to call it: the input/output name, or the gate id
    gate_type: GateType | None = None
    gate_label: str | None = None  # text drawn next to the gate in the image
    type_name: str | None = None  # how to say it: "AND gate", "4-to-1 multiplexer", "D flip-flop"
    in_pins: list[str] = []  # block pin names, in input order
    out_pins: list[str] = []  # block output names; the first is the default output
    sequential: bool = False  # holds state (flip-flop, latch, register, counter)
    width: int = 1
    level: int  # column: inputs 0, gates 1..n, outputs n+1
    x: float  # position from layout.py (abstract units, y grows upward)
    y: float


class IREdge(BaseModel):
    id: str
    source: str  # node id
    target: str  # node id
    pin: int | None = None  # 0-based input pin on a gate target, top to bottom
    pin_name: str | None = None  # block pin name at the target, e.g. "D", "CLK", "S0"
    source_pin: str | None = None  # which output of the source block, e.g. "QN"; None for its first output
    feedback: bool = False  # runs back from a later part to an earlier one (through a state element)


class CircuitIR(BaseModel):
    """The one graph every view reads. Built in code from the validated netlist."""

    version: int = 1
    kind: Literal["logic_circuit"] = "logic_circuit"
    title: str | None
    nodes: list[IRNode]
    edges: list[IREdge]


class TactileResult(BaseModel):
    """Tactile SVG pages built from the IR, checked against the tactile schematics style guide."""

    schematic_svg: str | None  # None when blocked by violations
    key_svg: str | None  # the facing key page (produced whenever the schematic is)
    violations: list[str]  # each names the failing guide rule
    extensions: list[str]  # choices the guide does not cover (ours)
    key: list[str] = []  # the key page's rows as print text, for braille files and screen readers


class ConvertMeta(BaseModel):
    provider: str
    model: str
    extraction_attempts: int
    description_fallback: bool
    timings_ms: dict[str, int]
    edited: Literal["json", "prompt"] | None = None  # how the user last corrected the circuit, if they did


class ConvertResponse(BaseModel):
    netlist: Netlist
    ir: CircuitIR
    validation: ValidationReport
    logic: LogicAnalysis
    latex: LatexResult
    description: Description
    render: RenderResult
    tactile: TactileResult
    meta: ConvertMeta


# --- Slide decks: finding circuits on a slide ---------------------------------


# The same kinds the single-image classifier uses (backend.figure_kinds).
DiagramType = FigureKind


class DetectedRegion(BaseModel):
    x_min: int = Field(description="Left edge of the box, from 0 (left of the slide) to 1000 (right).")
    y_min: int = Field(description="Top edge of the box, from 0 (top of the slide) to 1000 (bottom).")
    x_max: int = Field(description="Right edge of the box, 0 to 1000.")
    y_max: int = Field(description="Bottom edge of the box, 0 to 1000.")
    kind: Literal["hand_drawn", "printed", "photo", "screenshot", "other"] = Field(
        description="How the diagram was made: hand_drawn (sketch, whiteboard, tablet ink), printed (clean schematic), "
        "photo (photo of paper or a board), screenshot (from a simulator or tool), other."
    )
    in_scope: bool = Field(
        description="True for a digital logic circuit: gates (AND, OR, NOT, NAND, NOR, XOR, XNOR, buffer) and/or "
        "standard digital blocks (multiplexers, demultiplexers, decoders, encoders, half and full adders, adders, "
        "flip-flops, latches, registers, counters, shift registers) joined by wires. False for anything else: analog "
        "circuits, CPU or system block diagrams with unlabelled boxes, waveforms or timing diagrams on their own, "
        "truth tables, K-maps, state diagrams, equations, photos of chips, decoration."
    )
    diagram_type: DiagramType | None = Field(
        default=None,
        description="What kind of figure this is. circuit: a digital logic circuit (see in_scope). flowchart: boxes and "
        "arrows showing steps, decisions or flow. tree: one root, every other node has one parent. bt: a binary tree. "
        "ll: a linked list. chart: a bar, line, pie or scatter chart with axes or a legend. table: rows and columns of "
        "values or text. equation: a math equation or formula. other_diagram: any other diagram with structure worth describing (labelled anatomy or biology "
        "diagram, state or block diagram, timing diagram, analog circuit, K-map, infographic). illustration: a drawing or "
        "painting, a labelled figure of a thing, a comic strip. photograph: a photograph, micrograph, screenshot or "
        "video frame. decorative: a logo, headshot, border or other picture with no instructional content.",
    )
    what: str = Field(description="A few words saying what is in the box, e.g. 'hand-drawn full adder', 'RC low-pass filter'.")
    context: str = Field(
        default="",
        description="One or two sentences copied or condensed from the slide that someone needs to understand this "
        "figure: the slide's title, the figure's caption, or the nearby text that names or explains it. Empty if the "
        "slide gives none. Only text that is on the slide; never invent any.",
    )

    @model_validator(mode="after")
    def _agree(self):
        """diagram_type decides; without it, in_scope does. A circuit is in scope and nothing else is."""
        if self.diagram_type is None:
            self.diagram_type = "circuit" if self.in_scope else "other_diagram"
        self.in_scope = self.diagram_type == "circuit"
        return self


class SlideDetection(BaseModel):
    regions: list[DetectedRegion] = Field(
        description="One entry per separate diagram on the slide. Two drawings that are not wired together are two "
        "entries. Empty if the slide has no diagrams."
    )
