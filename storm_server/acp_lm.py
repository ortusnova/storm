"""A language model client backed by an Agent Client Protocol (ACP) stdio server (e.g. `agy acp`).

Implements the same drop-in interface as `AnthropicOAuthModel` and `knowledge_storm.lm.LitellmModel`
(`__call__` returning a list of strings, `log_usage`, `get_usage_and_reset`, `history`), so any ACP
agent can power Co-STORM, STORM, Visual output, and Product Hunt while using its own auth/subscription.

Protocol flow (JSON-RPC 2.0, newline-delimited over stdio):
  1. `initialize`
  2. `session/new` -> returns sessionId plus available models (`models.availableModels` or `configOptions`)
  3. optional `session/set_model` (fallback: `session/set_config_option` for `model`)
  4. `session/prompt` -> streams `session/update` (`agent_message_chunk`) notifications until response
"""

import atexit
import hashlib
import json
import logging
import os
import shlex
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from knowledge_storm.lm import LM

log = logging.getLogger("storm.acp")

PROTOCOL_VERSION = 1
DEFAULT_TIMEOUT_S = 300.0
LIST_TIMEOUT_S = 30.0
CACHE_DIR = Path(os.getenv("COSTORM_LM_CACHE", Path.home() / ".storm_local_cache")) / "acp"


class AcpError(Exception):
    """Raised when an ACP server fails to start, rejects a request, or times out."""


def _messages_to_prompt(messages: List[dict]) -> str:
    """Flatten chat messages into a single deterministic text prompt for ACP `session/prompt`."""
    if len(messages) == 1 and messages[0].get("role") == "user":
        return str(messages[0].get("content") or "")
    parts = []
    for msg in messages:
        role = (msg.get("role") or "user").strip().lower()
        content = msg.get("content")
        if isinstance(content, list):
            content = "\n".join(
                str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text"
            )
        else:
            content = str(content or "")
        if role == "system":
            parts.append(f"[System Instructions]\n{content}")
        elif role == "assistant":
            parts.append(f"[Assistant]\n{content}")
        else:
            parts.append(f"[User]\n{content}")
    return "\n\n".join(parts)


def _extract_models(session_result: dict) -> List[dict]:
    """Parse available models from ACP `session/new` response (`models` or `configOptions`)."""
    out: List[dict] = []
    seen = set()

    models_obj = session_result.get("models")
    if isinstance(models_obj, dict):
        avail = models_obj.get("availableModels") or models_obj.get("available_models") or []
        for item in avail:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("modelId") or item.get("model_id") or item.get("id") or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            name = str(item.get("name") or item.get("displayName") or mid).strip()
            out.append({"id": mid, "name": name})

    if not out:
        config_opts = session_result.get("configOptions") or session_result.get("config_options") or []
        for opt in config_opts:
            if not isinstance(opt, dict):
                continue
            if opt.get("id") == "model" or opt.get("category") == "model":
                for choice in opt.get("options") or []:
                    if not isinstance(choice, dict):
                        continue
                    mid = str(choice.get("value") or choice.get("id") or "").strip()
                    if not mid or mid in seen:
                        continue
                    seen.add(mid)
                    name = str(choice.get("name") or mid).strip()
                    out.append({"id": mid, "name": name})

    return out


def _extract_update_text(update: dict) -> str:
    """Pull assistant text out of an ACP `session/update` payload."""
    kind = update.get("sessionUpdate") or update.get("session_update") or update.get("type") or ""
    if kind not in ("agent_message_chunk", "agent_message"):
        return ""
    content = update.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") in (None, "text"):
            return str(content.get("text") or "")
        return ""
    if isinstance(content, list):
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") in (None, "text")
        )
    return ""


def _extract_usage(result: Any) -> Optional[dict]:
    if not isinstance(result, dict):
        return None
    usage = result.get("usage")
    if not isinstance(usage, dict):
        meta = result.get("_meta")
        if isinstance(meta, dict) and isinstance(meta.get("usage"), dict):
            usage = meta["usage"]
    if not isinstance(usage, dict):
        return None
    inp = usage.get("inputTokens", usage.get("input_tokens", usage.get("prompt_tokens")))
    out = usage.get("outputTokens", usage.get("output_tokens", usage.get("completion_tokens")))
    if inp is None and out is None:
        return None
    return {"input_tokens": int(inp or 0), "output_tokens": int(out or 0)}


class AcpConnection:
    """One stdio JSON-RPC 2.0 connection to an ACP server process."""

    def __init__(self, command: Sequence[str], cwd: Optional[str] = None, env: Optional[dict] = None):
        self.command = list(command)
        self.cwd = cwd or os.getcwd()
        self.env = env
        self._proc: Optional[subprocess.Popen] = None
        self._next_id = 1
        self._initialized = False
        self._lock = threading.Lock()
        self._stderr_lines: List[str] = []

    def _start(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        self._initialized = False
        self._stderr_lines = []
        run_env = os.environ.copy()
        if self.env:
            run_env.update(self.env)
        try:
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                cwd=self.cwd,
                env=run_env,
            )
        except OSError as e:
            raise AcpError(f"Could not start ACP command {self.command!r}: {e}") from e
        threading.Thread(target=self._drain_stderr, args=(self._proc.stderr,), daemon=True).start()

    def _drain_stderr(self, stream):
        if stream is None:
            return
        try:
            for line in stream:
                self._stderr_lines.append(line.rstrip())
                if len(self._stderr_lines) > 40:
                    self._stderr_lines = self._stderr_lines[-40:]
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        proc, self._proc, self._initialized = self._proc, None, False
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _send(self, payload: dict):
        assert self._proc is not None and self._proc.stdin is not None
        try:
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
        except OSError as e:
            raise AcpError(f"ACP write failed: {e}") from e

    def _read_message(self, deadline: float) -> dict:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise AcpError(f"ACP request timed out ({' '.join(self.command)}).")
            # Read one line; use a helper thread only if stdout might block past deadline.
            line = self._proc.stdout.readline()
            if line == "":
                tail = " | ".join(self._stderr_lines[-4:])
                self.close()
                raise AcpError(f"ACP server exited unexpectedly{': ' + tail if tail else ''}.")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                log.debug("Ignoring non-JSON line from ACP stdout: %s", line[:200])
                continue
            if isinstance(msg, dict):
                return msg

    def _handle_server_request(self, msg: dict):
        """Politely decline tool/permission requests when ACP is acting as a pure LM backend."""
        req_id = msg.get("id")
        method = msg.get("method", "")
        if method == "session/request_permission":
            self._send({"jsonrpc": "2.0", "id": req_id, "result": {"outcome": {"outcome": "cancelled"}}})
        else:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method {method!r} not supported by STORM LM client"},
                }
            )

    def _rpc(
        self,
        method: str,
        params: dict,
        *,
        timeout: float = DEFAULT_TIMEOUT_S,
        on_update=None,
    ) -> dict:
        req_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            msg = self._read_message(deadline)
            # Server-initiated request (has both id and method)
            if "method" in msg and "id" in msg:
                self._handle_server_request(msg)
                continue
            # Notification (method, no id)
            if "method" in msg and "id" not in msg:
                if msg.get("method") == "session/update" and on_update is not None:
                    update = (msg.get("params") or {}).get("update")
                    if isinstance(update, dict):
                        on_update(update)
                continue
            # Response
            if msg.get("id") == req_id:
                if "error" in msg and msg["error"] is not None:
                    err = msg["error"]
                    code = err.get("code") if isinstance(err, dict) else None
                    text = err.get("message") if isinstance(err, dict) else str(err)
                    raise AcpError(f"ACP {method} error ({code}): {text}")
                return msg.get("result") or {}

    def _ensure_initialized(self, timeout: float = LIST_TIMEOUT_S):
        self._start()
        if self._initialized:
            return
        self._rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "clientCapabilities": {},
                "clientInfo": {"name": "storm-server", "version": "0.1.0"},
            },
            timeout=timeout,
        )
        self._initialized = True

    def new_session(self, timeout: float = LIST_TIMEOUT_S) -> dict:
        self._ensure_initialized(timeout=timeout)
        return self._rpc("session/new", {"cwd": self.cwd, "mcpServers": []}, timeout=timeout)

    def set_model(self, session_id: str, model: str, timeout: float = LIST_TIMEOUT_S):
        if not model or model == "default":
            return
        try:
            self._rpc("session/set_model", {"sessionId": session_id, "modelId": model}, timeout=timeout)
        except AcpError as e:
            if "-32601" not in str(e) and "not found" not in str(e).lower():
                raise
            # Older/alternate ACP servers use session/set_config_option for model selection.
            self._rpc(
                "session/set_config_option",
                {"sessionId": session_id, "configId": "model", "value": model},
                timeout=timeout,
            )

    def prompt(self, text: str, *, model: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT_S) -> Tuple[str, Optional[dict]]:
        with self._lock:
            for attempt in range(2):
                try:
                    created = self.new_session(timeout=min(timeout, 60.0))
                    session_id = created.get("sessionId") or created.get("session_id")
                    if not session_id:
                        raise AcpError("ACP session/new returned no sessionId.")
                    current_model = None
                    if isinstance(created.get("models"), dict):
                        current_model = created["models"].get("currentModelId") or created["models"].get("current_model_id")
                    if model and model != "default" and model != current_model:
                        self.set_model(session_id, model, timeout=min(timeout, 30.0))

                    chunks: List[str] = []

                    def collect(update: dict):
                        piece = _extract_update_text(update)
                        if piece:
                            chunks.append(piece)

                    result = self._rpc(
                        "session/prompt",
                        {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
                        timeout=timeout,
                        on_update=collect,
                    )
                    # Best-effort close session so long-lived servers don't accumulate idle sessions.
                    try:
                        self._rpc("session/close", {"sessionId": session_id}, timeout=5.0)
                    except AcpError:
                        pass

                    reply = "".join(chunks).strip()
                    if not reply and isinstance(result, dict):
                        # Some minimal servers return text directly on result.
                        reply = str(result.get("text") or result.get("output") or "").strip()
                    return reply, _extract_usage(result)
                except AcpError:
                    self.close()
                    if attempt == 0:
                        continue
                    raise


def list_acp_models(command: Sequence[str], cwd: Optional[str] = None, timeout: float = LIST_TIMEOUT_S) -> List[dict]:
    """Start `command`, probe `initialize` + `session/new`, extract available models, and close."""
    conn = AcpConnection(command, cwd=cwd)
    try:
        created = conn.new_session(timeout=timeout)
        models = _extract_models(created)
        return models or [{"id": "default", "name": "Default"}]
    finally:
        conn.close()


_CONNECTIONS: Dict[Tuple[str, ...], AcpConnection] = {}
_POOL_LOCK = threading.Lock()


def _shared_connection(command: Sequence[str]) -> AcpConnection:
    key = tuple(command)
    with _POOL_LOCK:
        conn = _CONNECTIONS.get(key)
        if conn is None:
            conn = AcpConnection(command)
            _CONNECTIONS[key] = conn
        return conn


def _shutdown_all():
    with _POOL_LOCK:
        for conn in _CONNECTIONS.values():
            conn.close()
        _CONNECTIONS.clear()


atexit.register(_shutdown_all)


class AcpModel(LM):
    """Drop-in STORM/Co-STORM/Product Hunt LM backed by an ACP stdio agent."""

    def __init__(
        self,
        command: Sequence[str],
        model: str = "default",
        max_tokens: int = 4096,
        temperature: float = 0.0,
        timeout: float = DEFAULT_TIMEOUT_S,
        use_cache: Optional[bool] = None,
        **kwargs,
    ):
        super().__init__(model=model)
        self.command = list(command)
        self.model = model
        self.provider = "acp"
        self.timeout = timeout
        self.kwargs = {"model": model, "max_tokens": max_tokens, "temperature": temperature, **kwargs}
        if use_cache is None:
            use_cache = os.getenv("STORM_ACP_CACHE", "1") not in ("0", "false", "False")
        self.use_cache = use_cache
        self._usage_lock = threading.Lock()
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.history: List[dict] = []

    def _cache_path(self, prompt_text: str) -> Path:
        key = hashlib.sha256(
            json.dumps({"cmd": self.command, "model": self.model, "prompt": prompt_text}, sort_keys=True).encode()
        ).hexdigest()
        return CACHE_DIR / f"{key}.json"

    def log_usage(self, usage: dict):
        if not isinstance(usage, dict):
            return
        with self._usage_lock:
            self.prompt_tokens += int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
            self.completion_tokens += int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)

    def get_usage_and_reset(self):
        with self._usage_lock:
            usage = {self.model: {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens}}
            self.prompt_tokens = 0
            self.completion_tokens = 0
            return usage

    def basic_request(self, prompt: str, **kwargs):
        return self(prompt=prompt, **kwargs)

    def __call__(self, prompt: Optional[str] = None, messages: Optional[List[dict]] = None, **kwargs) -> List[str]:
        msg_list = messages if messages is not None else [{"role": "user", "content": prompt or ""}]
        prompt_text = _messages_to_prompt(msg_list)

        if self.use_cache:
            path = self._cache_path(prompt_text)
            if path.exists():
                try:
                    cached = json.loads(path.read_text())
                    text = str(cached.get("text") or "")
                    self.history.append({"prompt": prompt_text, "response": text, "cached": True})
                    return [text]
                except Exception:  # noqa: BLE001
                    pass

        conn = _shared_connection(self.command)
        text, usage = conn.prompt(prompt_text, model=self.model, timeout=self.timeout)
        if usage:
            self.log_usage(usage)
        else:
            # Estimate modest token counts only if ACP agent doesn't emit usage, or leave None?
            # Passing a zero-usage dict distinguishes live call from cache hit in LlmRecorder.
            self.log_usage({"input_tokens": 0, "output_tokens": 0})

        if self.use_cache:
            try:
                path = self._cache_path(prompt_text)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"text": text, "model": self.model}, ensure_ascii=False))
            except OSError:
                pass

        self.history.append({"prompt": prompt_text, "response": text, "cached": False})
        return [text]


def parse_acp_command(spec: Any) -> List[str]:
    if isinstance(spec, str):
        return shlex.split(spec)
    if isinstance(spec, (list, tuple)):
        return [str(x) for x in spec]
    raise ValueError(f"Invalid ACP command: {spec!r}")
