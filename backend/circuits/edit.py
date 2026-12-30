"""Corrections to a circuit after it was read: hand-edited JSON, or a change described in words.

Either way the result goes through the same clean-up and validation as a fresh
extraction, and then every view is rebuilt from it.
"""

from pydantic import ValidationError

from backend.circuits.validate import normalize_netlist, rename_gates, validate_netlist
from backend.circuits.prompts import load_prompt
from backend.circuits.model import Provider
from backend.circuits.schemas import Netlist, ValidationReport


class EditError(Exception):
    """The edit does not give a usable circuit; `problems` are shown to the user."""

    def __init__(self, problems: list[str]):
        super().__init__(" ".join(problems))
        self.problems = problems


def _reviewed(netlist: Netlist) -> Netlist:
    # Someone has now checked the circuit, so the model's doubts about the image no longer apply.
    n = netlist.model_copy(deep=True)
    n.is_logic_circuit = True
    n.confidence = 1.0
    return n


def _check(netlist: Netlist) -> tuple[Netlist, ValidationReport]:
    # Validate before renaming gates, so problems name the gates the way the user wrote them.
    netlist = normalize_netlist(_reviewed(netlist), rename=False)
    report = validate_netlist(netlist)
    if report.errors:
        raise EditError(report.errors)
    rename_gates(netlist)
    return netlist, validate_netlist(netlist)


def _field(loc: tuple) -> str:
    return ".".join(str(p) for p in loc) or "netlist"


def edit_from_json(data: dict, previous: Netlist | None = None) -> tuple[Netlist, ValidationReport]:
    """Check a netlist the user edited by hand. Fields they left out keep their previous values."""
    base = previous.model_dump() if previous else {"is_logic_circuit": True, "source_style": "unknown", "confidence": 1.0}
    merged = {**base, "notes": [], **data}
    try:
        netlist = Netlist.model_validate(merged)
    except ValidationError as e:
        raise EditError([f"{_field(err['loc'])}: {err['msg']}." for err in e.errors()]) from e
    return _check(netlist)


def _ask(netlist: Netlist, instruction: str, problems: list[str] | None = None) -> str:
    text = (
        "Current netlist:\n"
        f"{netlist.model_dump_json(indent=2)}\n\n"
        f"Requested change:\n{instruction.strip()}\n\n"
        "Return the whole corrected netlist."
    )
    if problems:
        text += (
            "\n\nYour previous answer had these problems:\n"
            + "\n".join(f"- {p}" for p in problems)
            + "\nFix them and return the whole netlist again."
        )
    return text


def edit_from_prompt(
    provider: Provider, netlist: Netlist, instruction: str, retries: int
) -> tuple[Netlist, ValidationReport, int]:
    """Ask the model to apply a change described in words, with corrective retries if the result is invalid."""
    system = load_prompt("edit")
    problems: list[str] | None = None
    attempts = 0
    while True:
        attempts += 1
        candidate = provider.edit_netlist(system, _ask(netlist, instruction, problems))
        candidate.source_style = netlist.source_style
        try:
            result, report = _check(candidate)
            return result, report, attempts
        except EditError as e:
            if attempts > retries:
                raise EditError(["The requested change did not give a valid circuit:", *e.problems]) from e
            problems = e.problems
