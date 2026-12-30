"""Runs the circuit pipeline: image -> netlist -> every view.

`run_pipeline` reads an image with the model. `rerender` rebuilds everything (description
included) from a corrected netlist. `deterministic_views` is the part that needs no model and is
rerun on every save, so stored views always match the stored netlist.
"""

import os
import time
from contextlib import contextmanager

from backend.circuits.circuitikz import generate_circuitikz
from backend.circuits.describe import describe_circuit
from backend.circuits.extract import extract_netlist
from backend.circuits.ir import build_ir
from backend.circuits.logic import analyze
from backend.circuits.model import Provider
from backend.circuits.preprocess import ImageError, preprocess_image
from backend.circuits.render import render_document
from backend.circuits.schemas import ConvertMeta, ConvertResponse, Netlist, ValidationReport
from backend.circuits.tactile import generate_tactile


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


MAX_IMAGE_SIDE = _int_env("CIRCUIT_MAX_IMAGE_SIDE", 1568)
EXTRACTION_RETRIES = _int_env("CIRCUIT_EXTRACTION_RETRIES", 1)
TRUTH_TABLE_MAX_INPUTS = _int_env("CIRCUIT_TRUTH_TABLE_MAX_INPUTS", 6)


def _timer(timings: dict[str, int]):
    @contextmanager
    def timed(step: str):
        start = time.perf_counter()
        yield
        timings[step] = round((time.perf_counter() - start) * 1000)

    return timed


class PipelineError(Exception):
    """The image could not be turned into a circuit; the message is shown to the person."""


def run_pipeline(image: bytes, provider: Provider) -> ConvertResponse:
    timings: dict[str, int] = {}
    timed = _timer(timings)

    with timed("preprocess"):
        try:
            png = preprocess_image(image, MAX_IMAGE_SIDE)
        except ImageError as e:
            raise PipelineError(str(e)) from e

    with timed("extract"):
        netlist, report, attempts = extract_netlist(provider, png, "image/png", EXTRACTION_RETRIES)
    if report.errors:
        raise PipelineError("Could not read a valid circuit from the image: " + " ".join(report.errors))

    return build_views(netlist, report, provider, timings, attempts)


def rerender(netlist: Netlist, report: ValidationReport, provider: Provider, edited: str) -> ConvertResponse:
    """Rebuild every view, description included, from a corrected netlist (no image is read)."""
    return build_views(netlist, report, provider, {}, 0, edited)


def deterministic_views(netlist: Netlist):
    """(ir, logic, tactile, latex): everything computed in code from the netlist alone."""
    ir = build_ir(netlist)
    logic = analyze(netlist, TRUTH_TABLE_MAX_INPUTS)
    tactile = generate_tactile(ir, logic)
    latex = generate_circuitikz(netlist)
    return ir, logic, tactile, latex


def build_views(
    netlist: Netlist,
    report: ValidationReport,
    provider: Provider,
    timings: dict[str, int],
    attempts: int,
    edited: str | None = None,
) -> ConvertResponse:
    timed = _timer(timings)

    with timed("views"):
        ir, logic, tactile, latex = deterministic_views(netlist)
    with timed("describe"):
        description, fallback = describe_circuit(provider, netlist, logic)
    if fallback:
        report.warnings.append("The description model call failed, so a simpler template description is shown.")
    with timed("render"):
        render = render_document(latex.document)

    return ConvertResponse(
        netlist=netlist,
        ir=ir,
        validation=report,
        logic=logic,
        latex=latex,
        description=description,
        render=render,
        tactile=tactile,
        meta=ConvertMeta(
            provider=provider.name,
            model=provider.model,
            extraction_attempts=attempts,
            description_fallback=fallback,
            timings_ms=timings,
            edited=edited,
        ),
    )
