"""Thin wrapper over an OpenAI-compatible API, used for all LLM/VLM calls.

Provider: OpenRouter (ACCESSFLOW_OPENROUTER_API_KEY).
"""

import base64
import mimetypes
import os
import time
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

OPENROUTER_BASE_URL = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
DEFAULT_MODEL = "google/gemini-3.1-flash-lite"

MODEL_EDGES = os.environ.get("LLM_MODEL_EDGES") or DEFAULT_MODEL
MODEL_SUMMARY = os.environ.get("LLM_MODEL_SUMMARY") or DEFAULT_MODEL
# Reading a chart image into a table. Defaults to the edges model (what chart reading used before it had
# its own setting), so changing LLM_MODEL_CHART changes only charts.
MODEL_CHART = os.environ.get("LLM_MODEL_CHART") or MODEL_EDGES
# Saying what kind of figure a picture is. A short answer from a cheap model.
MODEL_CLASSIFY = os.environ.get("LLM_MODEL_CLASSIFY") or DEFAULT_MODEL

_client: Optional[OpenAI] = None


def _env_key(name: str) -> str:
    """Read a key, dropping whitespace/quotes that sneak in via secret managers."""
    return os.environ.get(name, "").strip().strip("\"'").strip()


def is_configured() -> bool:
    """True when the OpenRouter key is set."""
    return bool(_env_key("ACCESSFLOW_OPENROUTER_API_KEY"))


def get_client() -> OpenAI:
    global _client
    if _client is None:
        api_key = _env_key("ACCESSFLOW_OPENROUTER_API_KEY")
        if not api_key:
            raise RuntimeError("Set ACCESSFLOW_OPENROUTER_API_KEY to use the AI model.")
        _client = OpenAI(base_url=OPENROUTER_BASE_URL, api_key=api_key)
    return _client


def _image_data_url(image_path: str) -> str:
    path = Path(image_path)
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{data}"


def complete(
    prompt: str,
    *,
    model: str,
    image_path: Optional[str] = None,
    json_mode: bool = False,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    retries: int = 3,
    retry_delay: float = 5.0,
) -> str:
    """Send one user message (optionally with an image) and return the reply text."""
    content = []
    if image_path:
        content.append({"type": "image_url", "image_url": {"url": _image_data_url(image_path)}})
    content.append({"type": "text", "text": prompt})

    kwargs = {"model": model, "messages": [{"role": "user", "content": content}]}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    if temperature is not None:
        kwargs["temperature"] = temperature
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens

    last_err: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            resp = get_client().chat.completions.create(**kwargs)
            return (resp.choices[0].message.content or "").strip()
        except Exception as e:  # network / rate limit / provider errors
            last_err = e
            cause = repr(e.__cause__) if e.__cause__ else ""
            print(f"LLM attempt {attempt}/{retries} via openrouter failed: {e} {cause}", flush=True)
            if attempt < retries:
                time.sleep(retry_delay * attempt)
    raise RuntimeError(f"LLM call failed after {retries} attempts: {str(last_err)[:300]} {repr(last_err.__cause__)[:200] if last_err and last_err.__cause__ else ''}".strip())


# --- Structured output (circuits) ---------------------------------------------------------------
#
# Circuit reading asks the model to fill in a Pydantic schema. The model is chosen per call, and
# every model goes through OpenRouter.

# Circuits default to Claude Haiku 5.5: it is the model the circuit prompts were tested on the
# most, not a requirement. Set LLM_MODEL_CIRCUIT to use another model.
CIRCUIT_DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
MODEL_CIRCUIT = os.environ.get("LLM_MODEL_CIRCUIT") or CIRCUIT_DEFAULT_MODEL

class LLMError(RuntimeError):
    """A model call failed. The message is safe to show to the person."""


def _client_for(model: str):
    """The client for one call; raises LLMError (safe to show) when there is no OpenRouter key."""
    if not is_configured():
        raise LLMError(f"The AI model {model} needs ACCESSFLOW_OPENROUTER_API_KEY, which is not set.")
    return get_client()


def image_content(image: bytes, media_type: str, text: str) -> list:
    """A user message made of one image and one piece of text, as OpenAI content parts."""
    data = base64.standard_b64encode(image).decode("ascii")
    return [{"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}},
            {"type": "text", "text": text}]


def structured_completion(schema, *, system: str, content, model: str, effort: Optional[str] = None,
                          max_tokens: int = 16000, temperature: Optional[float] = None):
    """Ask `model` to answer with an instance of the Pydantic `schema` and return it.

    `content` is the user message: a string, or a list of OpenAI content parts (text and
    image_url). `effort` ("low", "medium", "high") is sent to OpenRouter as the reasoning effort. Raises LLMError with a message that can be shown to the person.
    """
    import openai
    from pydantic import ValidationError

    client = _client_for(model)
    kwargs = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
        "response_format": schema,
    }
    if temperature is not None:
        kwargs["temperature"] = temperature
    if effort:
        kwargs["extra_body"] = {"reasoning": {"effort": effort}}
    try:
        completion = client.beta.chat.completions.parse(**kwargs)
    except openai.AuthenticationError as e:
        raise LLMError("The AI provider rejected the API key.") from e
    except openai.RateLimitError as e:
        raise LLMError("The AI provider's rate limit was reached. Wait a moment and try again.") from e
    except openai.APIStatusError as e:
        raise LLMError(f"The AI provider returned an error ({e.status_code}).") from e
    except openai.APIConnectionError as e:
        raise LLMError("Could not reach the AI provider.") from e
    except (openai.LengthFinishReasonError, openai.ContentFilterFinishReasonError, ValidationError) as e:
        raise LLMError("The model's answer was cut off or not in the expected format.") from e

    if not completion.choices:
        raise LLMError("The AI provider returned no answer.")
    message = completion.choices[0].message
    if getattr(message, "refusal", None):
        raise LLMError("The model declined to process this request.")
    if message.parsed is None:
        raise LLMError("The model did not answer in the expected format.")
    return message.parsed
