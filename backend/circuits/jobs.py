"""The work behind the circuit jobs, kept apart from the job runner so it can be tested on its own.

* `read_circuit_image`: an uploaded image read into a circuit (the process_circuit job).
* `edit_circuit`: a circuit changed by an instruction in words (the edit_circuit job).

Both return the fields the create page and the editor fill in. Neither returns the image, and
nothing is saved: the person reviews the result and saves it through POST or PUT /flowcharts,
where every view is rebuilt from the netlist again.
"""

from backend.circuits.edit import EditError, edit_from_prompt
from backend.circuits.model import ProviderError, get_provider
from backend.circuits.pipeline import PipelineError, rerender, run_pipeline
from backend.circuits.schemas import ConvertResponse, Netlist
from backend.circuits.storage import CircuitDataError, long_description_sections, parse_netlist, to_json_data

MAX_INSTRUCTION = 2000
EDIT_RETRIES = 1
DEFAULT_TITLE = "Logic circuit"


class CircuitJobError(Exception):
    """The job could not finish; the message is safe to show to the person."""


def stem_fields(result: ConvertResponse) -> dict:
    """A pipeline result as the STEM image fields (json_data, title, short_alt, summary...)."""
    # Imported here: summary_service pulls in the LLM client, which only jobs need.
    from backend.descriptions.summary_service import build_long_markdown_from_sections

    sections = long_description_sections(result.description)
    return {
        "json_data": to_json_data(result),
        "title": (result.netlist.title or "").strip() or DEFAULT_TITLE,
        "short_alt": result.description.short_alt,
        "summary": build_long_markdown_from_sections({k: v["text"] for k, v in sections.items()}),
        "long_description_sections": sections,
        "warnings": list(result.validation.warnings),
    }


def read_circuit_image(image: bytes) -> dict:
    try:
        result = run_pipeline(image, get_provider())
    except (PipelineError, ProviderError) as e:
        raise CircuitJobError(str(e)) from e
    return stem_fields(result)


def check_instruction(instruction) -> str:
    if not isinstance(instruction, str) or not instruction.strip():
        raise CircuitJobError("Describe the change to make, for example 'make G2 an OR gate'.")
    if len(instruction) > MAX_INSTRUCTION:
        raise CircuitJobError(f"Keep the change to at most {MAX_INSTRUCTION} characters.")
    return instruction.strip()


def edit_circuit(netlist_data: dict, instruction: str) -> dict:
    """Apply a change described in words, then rebuild every view (description included)."""
    instruction = check_instruction(instruction)
    try:
        netlist: Netlist = parse_netlist(netlist_data)
    except CircuitDataError as e:
        raise CircuitJobError(" ".join(e.problems)) from e
    try:
        provider = get_provider()
        edited, report, _ = edit_from_prompt(provider, netlist, instruction, EDIT_RETRIES)
        result = rerender(edited, report, provider, "prompt")
    except EditError as e:
        raise CircuitJobError(" ".join(e.problems)) from e
    except ProviderError as e:
        raise CircuitJobError(str(e)) from e
    return stem_fields(result)
