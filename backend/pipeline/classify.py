"""One picture -> what kind of figure it is (backend.figure_kinds).

This only classifies. It reads nothing into structure and saves nothing, so a wrong guess costs one
cheap model call and the person can correct it before anything else is sent anywhere. The image goes
to the AI model through OpenRouter, so the route only calls this when the person has agreed.
"""
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field

from backend.figure_kinds import FigureKind, stored_type

LLM_ASK = "What kind of figure is this picture?"
LLM_MAX_TOKENS = 300
LLM_TEMPERATURE = 0


class ClassifyError(Exception):
    """The picture could not be classified. The message is safe to show."""


class ImageKind(BaseModel):
    """What the model answers with."""

    kind: FigureKind = Field(description="The best single kind for this picture.")
    what: str = Field(description="A few words saying what the picture shows.", max_length=120)


@lru_cache
def _prompt() -> str:
    return (Path(__file__).parent / "prompts" / "classify.md").read_text(encoding="utf-8").strip()


def classify_image(image: bytes, media_type: str) -> dict:
    """{"kind", "stored_type", "what"} for the picture. Raises ClassifyError."""
    from backend import llm

    try:
        got = llm.structured_completion(
            ImageKind, system=_prompt(), content=llm.image_content(image, media_type, LLM_ASK),
            model=llm.MODEL_CLASSIFY, max_tokens=LLM_MAX_TOKENS, temperature=LLM_TEMPERATURE)
    except llm.LLMError as e:
        raise ClassifyError(f"The AI model could not look at this picture: {e}") from e
    return {"kind": got.kind, "stored_type": stored_type(got.kind), "what": got.what.strip()}
