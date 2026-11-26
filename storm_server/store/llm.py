"""Every model call, recorded with the job it belongs to: messages, outputs, tokens, timing.

The engines call a model client as `lm(prompt, **kwargs)` from many threads at once.
Recording wraps that call on each client. Token usage arrives through the client's
`log_usage` on the same thread, so it is caught per call with a thread-local.

On the subscription path a cache hit reports no usage, which marks the call as cached.
On the LiteLLM path (API keys) usage is reported for cache hits too, so those calls
cannot be told apart and are recorded as billed.
"""

import logging
import threading
import time
from typing import Callable, Optional

from .db import Database, model_row
from .models import LlmCall, LlmMessage, LlmOutput, now

log = logging.getLogger("storm")
_current = threading.local()


def _usage_counts(usage) -> tuple:
    """Anthropic reports input/output tokens, LiteLLM prompt/completion tokens."""
    if not isinstance(usage, dict):
        return None, None
    if "usage" in usage and isinstance(usage["usage"], dict):  # LiteLLM passes the response
        usage = usage["usage"]
    prompt = usage.get("input_tokens", usage.get("prompt_tokens"))
    completion = usage.get("output_tokens", usage.get("completion_tokens"))
    return prompt, completion


class LlmRecorder:
    def __init__(self, database: Database, current_job: Callable[[], Optional[str]]):
        self.database = database
        self.current_job = current_job

    def attach(self, lm, purpose: str, model_spec: str):
        """Record every call of `lm` from now on. Returns `lm`."""
        recorder = self
        log_usage = lm.log_usage

        def capture_usage(usage):
            if getattr(_current, "active", False):
                _current.usage = usage
            return log_usage(usage)

        lm.log_usage = capture_usage
        base = type(lm)

        def __call__(self, prompt=None, messages=None, **kwargs):
            _current.active, _current.usage = True, None
            started, clock = now(), time.monotonic()
            outputs, error = None, None
            try:
                outputs = base.__call__(self, prompt=prompt, messages=messages, **kwargs)
                return outputs
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
                raise
            finally:
                usage = _current.usage
                _current.active = False
                recorder.record(
                    purpose=purpose,
                    model_spec=model_spec,
                    messages=messages or [{"role": "user", "content": prompt or ""}],
                    outputs=outputs or [],
                    usage=usage,
                    started=started,
                    duration_ms=int((time.monotonic() - clock) * 1000),
                    error=error,
                )

        # The call goes through the type, so each client gets its own subclass.
        lm.__class__ = type(f"Recorded{base.__name__}", (base,), {"__call__": __call__})
        return lm

    def record(self, *, purpose, model_spec, messages, outputs, usage, started, duration_ms, error):
        job_id = self.current_job()
        if job_id is None:
            return
        prompt_tokens, completion_tokens = _usage_counts(usage)
        try:
            with self.database.write() as db:
                call = LlmCall(
                    job_id=job_id,
                    model_id=model_row(db, model_spec).id,
                    purpose=purpose,
                    started_at=started,
                    duration_ms=duration_ms,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cached=usage is None and error is None,
                    error=error,
                )
                db.add(call)
                db.flush()
                for position, message in enumerate(messages):
                    content = message.get("content")
                    if not isinstance(content, str):
                        content = str(content)
                    db.add(LlmMessage(call_id=call.id, position=position, role=message.get("role", "user"), content=content))
                for position, text in enumerate(outputs):
                    db.add(LlmOutput(call_id=call.id, position=position, text=text if isinstance(text, str) else str(text)))
        except Exception:  # noqa: BLE001 - a failed record must not fail the engine's call
            log.exception("Could not record a %s call", purpose)
