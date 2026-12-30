"""Image -> validated netlist, with one corrective retry when validation fails."""

from backend.circuits.validate import normalize_netlist, validate_netlist
from backend.circuits.prompts import load_prompt
from backend.circuits.model import Provider
from backend.circuits.schemas import Netlist, ValidationReport

FIRST_ASK = "Transcribe the logic circuit in this image into a netlist."


def _retry_ask(previous: Netlist, report: ValidationReport) -> str:
    problems = "\n".join(f"- {e}" for e in report.errors)
    return (
        f"{FIRST_ASK}\n\n"
        "A previous attempt produced this netlist:\n"
        f"{previous.model_dump_json(indent=2)}\n\n"
        f"It has these problems:\n{problems}\n\n"
        "Look at the image again and return a corrected netlist. Fix only what is wrong."
    )


def extract_netlist(
    provider: Provider, image: bytes, media_type: str, retries: int
) -> tuple[Netlist, ValidationReport, int]:
    system = load_prompt("extract")
    netlist = normalize_netlist(provider.extract_netlist(image, media_type, system, FIRST_ASK))
    report = validate_netlist(netlist)
    attempts = 1

    # Retrying an image with no circuit in it would not help.
    while report.errors and attempts <= retries and netlist.is_logic_circuit and netlist.gates:
        candidate = normalize_netlist(provider.extract_netlist(image, media_type, system, _retry_ask(netlist, report)))
        candidate_report = validate_netlist(candidate)
        attempts += 1
        if len(candidate_report.errors) <= len(report.errors):
            netlist, report = candidate, candidate_report

    return netlist, report, attempts
