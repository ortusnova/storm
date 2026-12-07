"""Model providers: who can serve a model, whether they are set up, and what they offer.

A model is chosen as `provider/model`, e.g. `anthropic-subscription/claude-sonnet-5-5`.
A bare model name (`claude-sonnet-5-5`, as older sessions and COSTORM_STRONG_MODEL
have it) goes to the first Anthropic provider that is set up, or the one COSTORM_AUTH
names. Adding a provider means adding a class to PROVIDERS.
"""

import json
import logging
import os
import shlex
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Sequence, Tuple

import requests

from . import acp_lm, anthropic_oauth

log = logging.getLogger("storm")

MODELS_TTL_S = 600
REQUEST_TIMEOUT = (5, 15)


class CredentialError(Exception):
    """The chosen provider is not set up."""


class Provider:
    id = ""
    label = ""
    #: How to enable it, shown when it is not.
    setup = ""
    #: Shown when the provider's model list cannot be fetched.
    fallback_models: Tuple[str, ...] = ()

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: Optional[Tuple[float, list, Optional[str]]] = None

    # -- to implement -----------------------------------------------------

    def available(self) -> bool:
        raise NotImplementedError

    def fetch_models(self) -> List[dict]:
        """[{id, name}] from the provider's API, best first."""
        raise NotImplementedError

    def make_lm(self, model: str, max_tokens: int):
        raise NotImplementedError

    # -- shared -----------------------------------------------------------

    def models(self, refresh: bool = False) -> Tuple[list, Optional[str]]:
        """The model list (cached) and, if the live list failed, why."""
        with self._lock:
            if self._cache and not refresh and time.time() - self._cache[0] < MODELS_TTL_S:
                return self._cache[1], self._cache[2]
        try:
            models, error = self.fetch_models(), None
        except Exception as e:  # noqa: BLE001 - a broken listing must not break the page
            log.warning("Listing %s models failed: %s", self.id, e)
            models, error = [{"id": m, "name": m} for m in self.fallback_models], f"Could not list models: {e}"
        with self._lock:
            self._cache = (time.time(), models, error)
        return models, error

    def describe(self, with_models: bool = True) -> dict:
        info = {"id": self.id, "label": self.label, "available": self.available(), "setup": self.setup}
        if with_models and info["available"]:
            info["models"], info["error"] = self.models()
        else:
            info["models"], info["error"] = [], None
        return info


# --------------------------------------------------------------------------- Anthropic


def _anthropic_models(headers: dict) -> List[dict]:
    r = requests.get(
        "https://api.anthropic.com/v1/models",
        params={"limit": 100},
        headers={"anthropic-version": "2023-06-01", **headers},
        timeout=REQUEST_TIMEOUT,
    )
    r.raise_for_status()
    return [{"id": m["id"], "name": m.get("display_name") or m["id"]} for m in r.json().get("data", [])]


ANTHROPIC_FALLBACK = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")


class AnthropicSubscription(Provider):
    id = "anthropic-subscription"
    label = "Claude subscription"
    setup = "Sign in with `./storm login` (or sign in to Claude in OpenCode)."
    fallback_models = ANTHROPIC_FALLBACK

    def available(self) -> bool:
        return anthropic_oauth.credentials_present()

    def fetch_models(self):
        from .anthropic_lm import CLAUDE_CODE_VERSION

        return _anthropic_models(
            {
                "authorization": f"Bearer {anthropic_oauth.usable_token().access}",
                "anthropic-beta": "oauth-2025-04-20",
                "user-agent": f"claude-cli/{CLAUDE_CODE_VERSION} (external, cli)",
            }
        )

    def make_lm(self, model, max_tokens):
        # The subscription path talks to /v1/messages directly: LiteLLM always
        # sends x-api-key and knows nothing about OAuth tokens.
        from .anthropic_lm import AnthropicOAuthModel

        return AnthropicOAuthModel(model=model, max_tokens=max_tokens, temperature=1.0)


class AnthropicApiKey(Provider):
    id = "anthropic-api"
    label = "Anthropic API"
    setup = "Set ANTHROPIC_API_KEY (environment or secrets.toml) and restart the server."
    fallback_models = ANTHROPIC_FALLBACK

    def available(self) -> bool:
        return bool(os.getenv("ANTHROPIC_API_KEY"))

    def fetch_models(self):
        return _anthropic_models({"x-api-key": os.environ["ANTHROPIC_API_KEY"]})

    def make_lm(self, model, max_tokens):
        from knowledge_storm.lm import LitellmModel

        # Recent Claude models reject temperature and top_p together, so only
        # temperature is set.
        return LitellmModel(
            model=f"anthropic/{model}", api_key=os.environ["ANTHROPIC_API_KEY"], max_tokens=max_tokens, temperature=1.0
        )


# --------------------------------------------------------------------------- OpenAI

#: OpenAI's model list includes embeddings, speech, images and old completions models.
_NOT_CHAT = ("embedding", "tts", "whisper", "dall-e", "audio", "realtime", "transcribe", "image",
             "moderation", "search", "davinci", "babbage", "instruct", "sora", "codex")


class OpenAIApiKey(Provider):
    id = "openai"
    label = "OpenAI API"
    setup = "Set OPENAI_API_KEY (environment or secrets.toml) and restart the server."
    fallback_models = ()

    def available(self) -> bool:
        return bool(os.getenv("OPENAI_API_KEY"))

    def fetch_models(self):
        r = requests.get(
            "https://api.openai.com/v1/models",
            headers={"authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            timeout=REQUEST_TIMEOUT,
        )
        r.raise_for_status()
        data = [m for m in r.json().get("data", []) if not any(word in m["id"] for word in _NOT_CHAT)]
        data.sort(key=lambda m: m.get("created", 0), reverse=True)
        return [{"id": m["id"], "name": m["id"]} for m in data]

    def make_lm(self, model, max_tokens):
        from knowledge_storm.lm import LitellmModel

        return LitellmModel(
            model=f"openai/{model}", api_key=os.environ["OPENAI_API_KEY"], max_tokens=max_tokens, temperature=1.0
        )


# --------------------------------------------------------------------------- ACP clients


class AcpProvider(Provider):
    """Any Agent Client Protocol (ACP) stdio server (e.g. `agy acp`, `opencode acp`)."""

    fallback_models = ("default",)

    def __init__(self, provider_id: str, label: str, command: Sequence[str], setup: str = ""):
        super().__init__()
        self.id = provider_id
        self.label = label
        self.command = list(command)
        self.setup = setup or f"Install `{self.command[0]}` on PATH to use {label}."

    def available(self) -> bool:
        return bool(self.command) and shutil.which(self.command[0]) is not None

    def fetch_models(self):
        return acp_lm.list_acp_models(self.command)

    def make_lm(self, model, max_tokens):
        return acp_lm.AcpModel(command=self.command, model=model, max_tokens=max_tokens)


class AgyAcpProvider(AcpProvider):
    """Antigravity CLI over ACP (`agy acp`)."""

    fallback_models = ("gemini-4-neon-high", "gemini-4-hydrogen-medium", "default")

    def __init__(self):
        cmd = shlex.split(os.getenv("STORM_AGY_ACP_CMD", "agy acp"))
        super().__init__(
            provider_id="agy-acp",
            label="Antigravity (agy acp)",
            command=cmd,
            setup="Install `agy` on PATH (or set STORM_AGY_ACP_CMD) and sign in with `agy acp --login`.",
        )


def _configured_acp_providers() -> List[Provider]:
    """Optional extra ACP clients from STORM_ACP_AGENTS (JSON array of {id, label, command})."""
    raw = (os.getenv("STORM_ACP_AGENTS") or "").strip()
    if not raw:
        return []
    try:
        entries = json.loads(raw)
    except ValueError as e:
        log.warning("Ignoring invalid STORM_ACP_AGENTS JSON: %s", e)
        return []
    out: List[Provider] = []
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict) or not item.get("id") or not item.get("command"):
            continue
        cmd = acp_lm.parse_acp_command(item["command"])
        out.append(AcpProvider(str(item["id"]), str(item.get("label") or item["id"]), cmd, str(item.get("setup") or "")))
    return out


# --------------------------------------------------------------------------- registry

PROVIDERS: List[Provider] = [
    AnthropicSubscription(),
    AnthropicApiKey(),
    OpenAIApiKey(),
    AgyAcpProvider(),
    *_configured_acp_providers(),
]
BY_ID = {p.id: p for p in PROVIDERS}
#: Where bare model names go, in order; COSTORM_AUTH picks one of the first two.
_BARE = {"oauth": "anthropic-subscription", "api-key": "anthropic-api"}


def provider(provider_id: str) -> Provider:
    try:
        return BY_ID[provider_id]
    except KeyError:
        raise CredentialError(f"Unknown model provider {provider_id!r}.") from None


def resolve(spec: str, auth: Optional[str] = None) -> Tuple[Provider, str]:
    """`provider/model` or a bare Anthropic model name → (provider, model)."""
    spec = (spec or "").strip()
    head, _, rest = spec.partition("/")
    if rest and head in BY_ID:
        chosen = BY_ID[head]
        if not chosen.available():
            raise CredentialError(f"{chosen.label} is not set up. {chosen.setup}")
        return chosen, rest
    auth = auth or os.getenv("COSTORM_AUTH", "auto")
    if auth in _BARE:
        chosen = BY_ID[_BARE[auth]]
        if not chosen.available():
            raise CredentialError(f"{chosen.label} is not set up. {chosen.setup}")
        return chosen, spec
    for provider_id in ("anthropic-subscription", "anthropic-api"):
        if BY_ID[provider_id].available():
            return BY_ID[provider_id], spec
    raise CredentialError(
        "No Claude credential found. Sign in to your subscription with `./storm login`, "
        "or set ANTHROPIC_API_KEY (environment or secrets.toml) to bill an API account."
    )


def full_spec(spec: str, auth: Optional[str] = None) -> str:
    """The `provider/model` a spec means right now, or the spec itself if nothing serves it."""
    try:
        chosen, model = resolve(spec, auth)
        return f"{chosen.id}/{model}"
    except CredentialError:
        return spec


def describe_all(with_models: bool = True) -> list:
    with ThreadPoolExecutor(max_workers=len(PROVIDERS)) as pool:
        return list(pool.map(lambda p: p.describe(with_models), PROVIDERS))
