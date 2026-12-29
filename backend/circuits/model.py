"""The AI model behind circuit reading: one interface, an LLM implementation and an offline mock.

The LLM implementation goes through `backend.llm.structured_completion`, so model names come from
the environment (`LLM_MODEL_CIRCUIT`), never from a request.
"""

import base64
import io
import logging
import os
from abc import ABC, abstractmethod

from backend import llm
from backend.circuits.schemas import Description, DetectedRegion, Gate, Netlist, Output, SlideDetection

log = logging.getLogger(__name__)

# Reasoning effort per call, as tuned for the capstone (sent to OpenRouter only).
EXTRACT_EFFORT = os.environ.get("CIRCUIT_EXTRACT_EFFORT", "medium")
DESCRIBE_EFFORT = os.environ.get("CIRCUIT_DESCRIBE_EFFORT", "low")


class ProviderError(Exception):
    """A model call failed in a way the person should hear about. The message is safe to show."""


class Provider(ABC):
    name: str
    model: str

    @abstractmethod
    def extract_netlist(self, image: bytes, media_type: str, system: str, user_text: str) -> Netlist:
        """Look at a circuit image and return its netlist."""

    @abstractmethod
    def describe(self, system: str, user_text: str) -> Description:
        """Write an accessible description from a text summary of the circuit."""

    def edit_netlist(self, system: str, user_text: str) -> Netlist:
        """Apply a change described in words to a netlist given as text, and return the new netlist."""
        raise ProviderError("This model cannot apply changes described in words. Edit the netlist instead.")

    def detect_circuits(self, image: bytes, media_type: str, system: str, user_text: str) -> SlideDetection:
        """Find the diagrams on a slide image and say which are logic circuits."""
        raise ProviderError("This model cannot find circuits on slides. Draw the boxes by hand instead.")


def _image_content(image: bytes, media_type: str, user_text: str) -> list:
    data_url = f"data:{media_type};base64,{base64.standard_b64encode(image).decode('ascii')}"
    return [{"type": "image_url", "image_url": {"url": data_url}}, {"type": "text", "text": user_text}]


class LLMProvider(Provider):
    name = "llm"

    def __init__(self, model: str):
        self.model = model

    def _parse(self, schema, system, content, effort):
        try:
            return llm.structured_completion(schema, system=system, content=content, model=self.model, effort=effort)
        except llm.LLMError as e:
            raise ProviderError(str(e)) from e

    def extract_netlist(self, image, media_type, system, user_text):
        return self._parse(Netlist, system, _image_content(image, media_type, user_text), EXTRACT_EFFORT)

    def detect_circuits(self, image, media_type, system, user_text):
        return self._parse(SlideDetection, system, _image_content(image, media_type, user_text), EXTRACT_EFFORT)

    def describe(self, system, user_text):
        return self._parse(Description, system, user_text, DESCRIBE_EFFORT)

    def edit_netlist(self, system, user_text):
        return self._parse(Netlist, system, user_text, EXTRACT_EFFORT)


HALF_ADDER = Netlist(
    is_logic_circuit=True,
    title="Half adder",
    inputs=["A", "B"],
    gates=[
        Gate(id="XOR1", type="XOR", inputs=["A", "B"]),
        Gate(id="AND1", type="AND", inputs=["A", "B"]),
    ],
    outputs=[Output(name="S", source="XOR1"), Output(name="C", source="AND1")],
    source_style="printed",
    confidence=1.0,
    notes=["Mock model: this netlist is fixed and ignores the uploaded image."],
)


class MockProvider(Provider):
    """Offline model for tests and local development: always "sees" a half adder.

    `detect_circuits` boxes whatever ink is on the slide below its top tenth (where titles sit).
    `describe` raises so the template description is used, and `edit_netlist` (the default)
    raises because it cannot read words.
    """

    name = "mock"
    model = "mock-half-adder"

    def extract_netlist(self, image, media_type, system, user_text):
        return HALF_ADDER.model_copy(deep=True)

    def describe(self, system, user_text):
        raise ProviderError("The mock model does not write descriptions.")

    def detect_circuits(self, image, media_type, system, user_text):
        from PIL import Image, ImageOps

        img = ImageOps.grayscale(Image.open(io.BytesIO(image)))
        w, h = img.size
        body = img.crop((0, h // 10, w, h))
        ink = body.point(lambda v: 255 if v < 128 else 0).getbbox()
        if not ink:
            return SlideDetection(regions=[])
        left, top, right, bottom = ink
        top += h // 10
        bottom += h // 10

        def scale(v, size):
            return max(0, min(1000, round(v * 1000 / size)))

        return SlideDetection(regions=[DetectedRegion(
            x_min=max(0, scale(left, w) - 10), y_min=max(0, scale(top, h) - 10),
            x_max=min(1000, scale(right, w) + 10), y_max=min(1000, scale(bottom, h) + 10),
            kind="printed", in_scope=True, what="Mock model: everything drawn on the slide",
        )])


def mock_enabled() -> bool:
    if os.environ.get("CIRCUITS_MOCK") != "1":
        return False
    if os.environ.get("K_SERVICE"):
        # Same rule as AUTH_MODE=dev: test-only behaviour never runs on a deployed service.
        raise RuntimeError("CIRCUITS_MOCK=1 is not allowed on a deployed service")
    return True


def resolved_model() -> str | None:
    """The model circuits will use here (LLM_MODEL_CIRCUIT, default Claude Haiku 5.5, through
    OpenRouter), or None when no OpenRouter key is set."""
    return llm.MODEL_CIRCUIT if llm.is_configured() else None


def get_provider() -> Provider:
    if mock_enabled():
        return MockProvider()
    model = resolved_model()
    if model is None:
        raise ProviderError("No AI model is configured for reading circuits.")
    return LLMProvider(model)


def provider_status() -> dict:
    """What circuit reading can do here (no configuration values beyond the model name)."""
    if mock_enabled():
        return {"available": True, "model": MockProvider.model}
    model = resolved_model()
    return {"available": model is not None, "model": model}
