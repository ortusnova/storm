"""Provider-agnostic structured JSON & text helpers over any storm LM (API, OAuth, or ACP)."""

import json
import re
from typing import Type, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S | re.I)


def _extract_json_blob(raw: str) -> str:
    text = (raw or "").strip()
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    if text.startswith("{") or text.startswith("["):
        return text
    # Find the outermost JSON object in surrounding prose.
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def call_text(lm, system: str, user: str) -> str:
    """Invoke any storm LM with system + user messages and return the text reply."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    outputs = lm(messages=messages)
    if isinstance(outputs, list):
        return str(outputs[0] if outputs else "").strip()
    return str(outputs or "").strip()


def call_json(lm, system: str, user: str, model_cls: Type[T], max_retries: int = 2) -> T:
    """Invoke any storm LM and parse/validate a Pydantic model with bounded repair retries."""
    schema_hint = json.dumps(model_cls.model_json_schema(), ensure_ascii=False)
    full_system = (
        f"{system}\n\n"
        "Respond with ONLY a valid JSON object matching this JSON Schema (no markdown fences, no commentary):\n"
        f"{schema_hint}"
    )
    messages = [{"role": "system", "content": full_system}, {"role": "user", "content": user}]
    last_error = ""
    for attempt in range(max_retries + 1):
        outputs = lm(messages=messages)
        raw = str(outputs[0] if isinstance(outputs, list) and outputs else outputs or "").strip()
        blob = _extract_json_blob(raw)
        try:
            data = json.loads(blob)
            return model_cls.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as e:
            last_error = str(e)
            if attempt >= max_retries:
                break
            messages = [
                {"role": "system", "content": full_system},
                {"role": "user", "content": user},
                {"role": "assistant", "content": raw[:4000]},
                {
                    "role": "user",
                    "content": (
                        f"Your previous reply did not validate as JSON matching the schema: {last_error[:600]}\n"
                        "Return ONLY the corrected raw JSON object."
                    ),
                },
            ]
    raise ValueError(f"Model did not return valid {model_cls.__name__} JSON: {last_error}")
