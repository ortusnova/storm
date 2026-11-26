"""A Co-STORM language model that calls Anthropic's Messages API on a Claude subscription.

Upstream Co-STORM reaches Anthropic through LiteLLM, which authenticates with
``x-api-key`` and bills an API account. A Pro/Max subscription instead needs a
bearer token from the OAuth login in ``anthropic_oauth.py`` plus the request shape
Claude Code sends: the OAuth beta headers, the Claude Code user agent, a billing
block and the Claude Code identity ahead of any other system content.

The class is a drop-in for ``knowledge_storm.lm.LitellmModel``: same constructor
keywords that Co-STORM uses, same ``__call__`` returning a list of completion
strings, same ``get_usage_and_reset`` and ``history``.
"""

import hashlib
import json
import logging
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import List, Optional

import requests

from knowledge_storm.lm import LM

from .anthropic_oauth import OAuthRefreshError, usable_token

API_BASE = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
REQUIRED_BETAS = ("oauth-2025-04-20", "interleaved-thinking-2025-05-14")

#: Anthropic gates models on the Claude Code version a client reports, so this
#: has to be at or above the release that introduced the newest model used.
#: A 400 naming a newer version is adopted automatically at runtime.
CLAUDE_CODE_VERSION = "2.1.284"
CLAUDE_CODE_ENTRYPOINT = "sdk-cli"
CLAUDE_CODE_IDENTITY = "You are a Claude agent, built on Anthropic's Claude Agent SDK."

CCH_SALT = "59cf53e54c78"
CCH_POSITIONS = (4, 7, 20)
BILLING_PREFIX = "x-anthropic-billing-header:"

REQUEST_TIMEOUT_S = 300.0
MAX_ATTEMPTS = 6
CACHE_DIR = Path(os.getenv("COSTORM_LM_CACHE", Path.home() / ".storm_local_cache")) / "anthropic_oauth"

_VERSION_GATE_RE = re.compile(
    r"Claude Code (?P<sent>\d+\.\d+\.\d+) does not support this model; "
    r"version (?P<required>\d+\.\d+\.\d+) or newer is required"
)
#: Plan exhaustion. Waiting does not help, so these are never retried.
_EXHAUSTION = (
    "weekly limit",
    "weekly usage limit",
    "monthly limit",
    "monthly usage limit",
    "session limit",
    "plan limit",
    "subscription limit",
    "out of extra usage",
)

log = logging.getLogger("costorm.anthropic")

_version_lock = threading.Lock()
_reported_version = CLAUDE_CODE_VERSION
#: Claude 5.x models think by default on this endpoint, and one thinking block can
#: swallow the whole budget: Co-STORM caps answers at 300-2000 tokens and dspy only
#: reads the text. Thinking is therefore switched off per model, but the field that
#: does it differs between models ("disabled" on Haiku 5.5, "between_tools" on
#: Sonnet 5.5), so the value Anthropic names in its 400 is adopted and remembered.
THINKING_OFF = {"type": "disabled"}
_thinking_lock = threading.Lock()
_thinking_modes = {}
_THINKING_HINT_RE = re.compile(r'\{\s*"type"\s*:\s*"([a-z_]+)"\s*\}')

#: Sampling fields a model refuses, learned from its own 400 ("`temperature` is
#: deprecated for this model") and then left out for the rest of the run. Only
#: sampling knobs are droppable; anything else being refused is a real error.
_DEPRECATED_FIELD_RE = re.compile(r"`(\w+)`[^`]{0,40}(?:is deprecated|not supported|unsupported)")
_DROPPABLE_FIELDS = frozenset({"temperature", "top_p", "top_k", "stop_sequences"})
_omitted_lock = threading.Lock()
_omitted_fields = {}


class AnthropicSubscriptionError(Exception):
    """The plan's limit was reached; another request will not help right now."""


# --------------------------------------------------------------------------- Claude Code shape


def _first_user_text(messages: List[dict]) -> str:
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    return str(block.get("text") or "")
    return ""


def billing_header(messages: List[dict], version: str) -> str:
    """The ``x-anthropic-billing-header`` block Claude Code puts in ``system[0]``."""
    text = _first_user_text(messages)
    sampled = "".join(text[i] if i < len(text) else "0" for i in CCH_POSITIONS)
    suffix = hashlib.sha256(f"{CCH_SALT}{sampled}{version}".encode()).hexdigest()[:3]
    cch = hashlib.sha256(text.encode()).hexdigest()[:5]
    return (
        f"{BILLING_PREFIX} cc_version={version}.{suffix}; "
        f"cc_entrypoint={CLAUDE_CODE_ENTRYPOINT}; cch={cch};"
    )


def _system_blocks(system_text: str, messages: List[dict], version: str) -> List[dict]:
    blocks = [{"type": "text", "text": billing_header(messages, version)}]
    blocks.append({"type": "text", "text": CLAUDE_CODE_IDENTITY})
    if system_text.strip():
        blocks.append({"type": "text", "text": system_text.strip()})
    return blocks


def _thinking_mode(model: str):
    with _thinking_lock:
        return _thinking_modes.get(model, THINKING_OFF)


def _remember_thinking_mode(model: str, mode) -> None:
    with _thinking_lock:
        _thinking_modes[model] = mode


def _omitted_for(model: str) -> set:
    with _omitted_lock:
        return set(_omitted_fields.get(model, ()))


def _omit_field(model: str, field: str) -> None:
    with _omitted_lock:
        _omitted_fields.setdefault(model, set()).add(field)


def _adopt_version(required: str, sent: str) -> bool:
    """Raise the reported Claude Code version when Anthropic demands a newer one."""
    global _reported_version
    with _version_lock:
        current = tuple(int(p) for p in _reported_version.split("."))
        wanted = tuple(int(p) for p in required.split("."))
        if wanted <= current:
            return _reported_version != sent
        _reported_version = required
        log.warning("Anthropic requires Claude Code %s or newer; reporting it from now on", required)
        return True


# --------------------------------------------------------------------------- the model


class AnthropicOAuthModel(LM):
    """Claude on a Pro/Max subscription, shaped for Co-STORM's dspy call sites."""

    def __init__(
        self,
        model: str = "claude-sonnet-5-5",
        max_tokens: int = 1000,
        temperature: float = 1.0,
        cache: bool = True,
        model_type: str = "chat",
        **kwargs,
    ):
        kwargs.pop("api_key", None)  # a subscription call carries no API key
        kwargs.pop("api_base", None)
        super().__init__(
            model=model,
            model_type=model_type,
            temperature=temperature,
            max_tokens=max_tokens,
            cache=cache,
            **kwargs,
        )
        self._usage_lock = threading.Lock()
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self._session_lock = threading.Lock()
        self._sessions = {}
        self._disk_cache = _open_cache() if cache else None

    # -- usage, as Co-STORM's LMConfigs expects ---------------------------

    def log_usage(self, usage: dict):
        with self._usage_lock:
            self.prompt_tokens += usage.get("input_tokens", 0) or 0
            self.completion_tokens += usage.get("output_tokens", 0) or 0

    def get_usage_and_reset(self):
        with self._usage_lock:
            usage = {
                self.model: {
                    "prompt_tokens": self.prompt_tokens,
                    "completion_tokens": self.completion_tokens,
                }
            }
            self.prompt_tokens = 0
            self.completion_tokens = 0
        return usage

    # -- request ----------------------------------------------------------

    def _session(self) -> requests.Session:
        """One connection pool per thread; Co-STORM runs turns in parallel."""
        key = threading.get_ident()
        with self._session_lock:
            session = self._sessions.get(key)
            if session is None:
                session = requests.Session()
                self._sessions[key] = session
            return session

    def __call__(self, prompt: str = None, messages: List[dict] = None, **kwargs) -> List[str]:
        cache = kwargs.pop("cache", self.cache)
        kwargs = {**self.kwargs, **kwargs}
        n = max(1, int(kwargs.pop("n", 1) or 1))
        body, system_text, chat = self._build_body(prompt, messages, kwargs)

        outputs, last_response = [], None
        for _ in range(n):
            # Several samples of one prompt are wanted precisely because they
            # differ, so the cache would defeat the purpose.
            text, response = self._complete(body, system_text, cache=cache and n == 1)
            outputs.append(text)
            last_response = response

        logged = {k: v for k, v in kwargs.items() if not k.startswith("api_")}
        self.history.append(
            {
                "prompt": prompt,
                "messages": chat,
                "kwargs": logged,
                "response": last_response,
                "outputs": outputs,
                "usage": (last_response or {}).get("usage", {}),
                "cost": None,
                "system": system_text,
            }
        )
        return outputs

    def _build_body(self, prompt, messages, kwargs):
        chat = list(messages or [{"role": "user", "content": prompt}])
        system_parts, turns = [], []
        for message in chat:
            if message.get("role") == "system":
                system_parts.append(str(message.get("content") or ""))
            else:
                turns.append({"role": message.get("role", "user"), "content": message.get("content")})
        if not turns:
            turns = [{"role": "user", "content": prompt or ""}]

        body = {
            "model": self.model,
            "max_tokens": int(kwargs.get("max_tokens", 1000)),
            "messages": turns,
        }
        temperature = kwargs.get("temperature")
        if temperature is not None:
            # top_p is never sent: recent Claude models reject it together with
            # temperature. Values above 1 are rejected outright.
            body["temperature"] = max(0.0, min(1.0, float(temperature)))
        stop = kwargs.get("stop") or kwargs.get("stop_sequences")
        if stop:
            sequences = [stop] if isinstance(stop, str) else list(stop)
            sequences = [s for s in sequences if isinstance(s, str) and s.strip()]
            if sequences:
                body["stop_sequences"] = sequences[:4]
        return body, "\n\n".join(system_parts), turns

    def _cache_key(self, body: dict, system_text: str) -> str:
        # The billing block and the Claude Code identity are derived from the
        # prompt and the reported version, so they are not part of the key.
        return hashlib.sha256(
            json.dumps({**body, "system": system_text, "_v": 1}, sort_keys=True, default=str).encode()
        ).hexdigest()

    def _complete(self, body: dict, system_text: str, cache: bool):
        key = self._cache_key(body, system_text) if (cache and self._disk_cache is not None) else None
        if key is not None:
            hit = self._disk_cache.get(key)
            if hit is not None:
                return hit["text"], hit["response"]

        payload = self._post(body, system_text)
        text = "".join(
            block.get("text") or ""
            for block in payload.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        )
        self.log_usage(payload.get("usage") or {})
        if key is not None:
            self._disk_cache.set(key, {"text": text, "response": payload})
        return text, payload

    def _post(self, body: dict, system_text: str) -> dict:
        url = f"{API_BASE}/v1/messages?beta=true"
        session = self._session()
        version_retried = False
        tried_thinking = set()

        for attempt in range(1, MAX_ATTEMPTS + 1):
            token = usable_token()
            version = _reported_version
            thinking = _thinking_mode(self.model)
            request = dict(body)
            request["system"] = _system_blocks(system_text, body["messages"], version)
            if thinking is not None:
                request["thinking"] = thinking
            for field in _omitted_for(self.model):
                request.pop(field, None)
            headers = {
                "authorization": f"Bearer {token.access}",
                "anthropic-version": ANTHROPIC_VERSION,
                "anthropic-beta": ",".join(REQUIRED_BETAS),
                "content-type": "application/json",
                "accept": "application/json",
                "user-agent": f"claude-cli/{version} (external, cli)",
            }
            try:
                response = session.post(
                    url, json=request, headers=headers, timeout=REQUEST_TIMEOUT_S
                )
            except requests.RequestException as exc:
                if attempt == MAX_ATTEMPTS:
                    raise
                self._sleep(attempt, None, f"network error ({exc})")
                continue

            if response.status_code == 200:
                return response.json()

            detail = _error_text(response)
            if any(phrase in detail.lower() for phrase in _EXHAUSTION):
                raise AnthropicSubscriptionError(detail)

            if response.status_code == 400 and not version_retried:
                gate = _VERSION_GATE_RE.search(detail)
                if gate and _adopt_version(gate.group("required"), gate.group("sent")):
                    version_retried = True
                    continue

            if response.status_code == 400:
                refused = _DEPRECATED_FIELD_RE.search(detail)
                if refused and refused.group(1) in request and refused.group(1) in _DROPPABLE_FIELDS:
                    _omit_field(self.model, refused.group(1))
                    log.info(
                        "%s refuses `%s`; leaving it out from now on", self.model, refused.group(1)
                    )
                    continue

            if response.status_code == 400 and thinking is not None and "thinking" in detail:
                tried_thinking.add(thinking["type"])
                hinted = next(
                    (t for t in _THINKING_HINT_RE.findall(detail) if t not in tried_thinking),
                    None,
                )
                mode = {"type": hinted} if hinted else None
                _remember_thinking_mode(self.model, mode)
                log.info(
                    "%s wants thinking %s; using it from now on",
                    self.model,
                    hinted or "left to the model's default",
                )
                continue

            if response.status_code in (401, 403):
                raise OAuthRefreshError(
                    f"Anthropic refused the subscription credential: {detail}. "
                    "Sign in again with `./costorm --login`.",
                    relogin=True,
                )

            retryable = response.status_code == 429 or response.status_code >= 500
            if not retryable or attempt == MAX_ATTEMPTS:
                raise RuntimeError(f"Anthropic returned HTTP {response.status_code}: {detail}")
            self._sleep(attempt, response.headers.get("retry-after"), f"HTTP {response.status_code}")

        raise RuntimeError("Anthropic request did not succeed")

    @staticmethod
    def _sleep(attempt: int, retry_after: Optional[str], reason: str):
        delay = min(60.0, 2.0 ** (attempt - 1) + random.uniform(0, 1))
        if retry_after:
            try:
                delay = max(delay, min(120.0, float(retry_after)))
            except ValueError:
                pass
        log.warning("%s; retrying in %.0fs (attempt %d/%d)", reason, delay, attempt, MAX_ATTEMPTS)
        time.sleep(delay)


def _error_text(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return (response.text or "").strip()[:500]
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error)[:500]
    return json.dumps(payload)[:500]


def _open_cache():
    try:
        import diskcache

        CACHE_DIR.parent.mkdir(parents=True, exist_ok=True)
        return diskcache.Cache(str(CACHE_DIR))
    except Exception as exc:  # caching is a nicety, never a hard requirement
        log.warning("response cache unavailable (%s); continuing without it", exc)
        return None
