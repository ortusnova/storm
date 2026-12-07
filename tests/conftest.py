import shutil
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from storm_server import providers
from storm_server.app import create_app
from storm_server.core import Settings
from storm_server.costorm_session import CoStormSession
from storm_server.storm_session import StormSession

from . import fakes

ROOT = Path(__file__).resolve().parent.parent
#: The earlier version's session folders: still in place, or already imported and moved.
SAVED_SESSIONS = next((p for p in (ROOT / "sessions", ROOT / "sessions.imported") if p.is_dir()), ROOT / "sessions")


@pytest.fixture
def fake_engines(monkeypatch):
    """Both engines replaced by the fakes; returns the STORM runners that were built."""
    storm_runners = []
    options = {"fail_at": None, "no_sources": False, "visual": None, "visual_prompts": []}

    def ensure_runner(self):
        if self.runner is None:
            self.runner = fakes.FakeCoStormRunner(self)
        return self.runner

    def build_runner(self, scratch):
        runner = fakes.FakeStormRunner(self, scratch, fail_at=options["fail_at"], no_sources=options["no_sources"])
        self.rm = options.get("rm")
        storm_runners.append(runner)
        return runner

    # No real search engine is reached from the tests.
    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("STORM_SEARCH", "keenable")
    from storm_server import search

    search.SEARCH_BY_ID["searxng"]._health = (0.0, False)
    # Providers as on a machine with Antigravity ACP and Claude subscription, without API keys or network.
    monkeypatch.setattr(providers.AnthropicSubscription, "available", lambda self: True)
    monkeypatch.setattr(providers.AnthropicApiKey, "available", lambda self: False)
    monkeypatch.setattr(providers.OpenAIApiKey, "available", lambda self: False)
    monkeypatch.setattr(providers.AgyAcpProvider, "available", lambda self: True)
    monkeypatch.setattr(
        providers.AnthropicSubscription,
        "fetch_models",
        lambda self: [{"id": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5"}, {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5"}],
    )
    monkeypatch.setattr(
        providers.AgyAcpProvider,
        "fetch_models",
        lambda self: [
            {"id": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
            {"id": "gemini-4-hydrogen-medium", "name": "Gemini 4 Hydrogen (Medium)"},
        ],
    )
    monkeypatch.setattr(providers.AnthropicSubscription, "make_lm", lambda self, model, max_tokens: fakes.FakeVisualLM(options))
    monkeypatch.setattr(providers.AgyAcpProvider, "make_lm", lambda self, model, max_tokens: fakes.FakeVisualLM(options))
    for p in providers.PROVIDERS:
        p._cache = None
    monkeypatch.setattr(CoStormSession, "_ensure_runner", ensure_runner)
    monkeypatch.setattr(StormSession, "_build_runner", build_runner)
    fakes.GATE.set()
    yield {"storm_runners": storm_runners, "options": options}
    fakes.GATE.set()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """No test touches the real database, logs or session folders."""
    monkeypatch.setenv("STORM_DB", str(tmp_path / "storm.db"))
    monkeypatch.setenv("STORM_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.fixture
def settings(tmp_path):
    return Settings(legacy_sessions_dir=tmp_path / "legacy", db_path=tmp_path / "storm.db")


@pytest.fixture
def client(settings, fake_engines):
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def saved_sessions(tmp_path):
    """A copy of the session folders of the earlier version, so tests can't change them."""
    if not SAVED_SESSIONS.is_dir() or not any(p.is_dir() for p in SAVED_SESSIONS.iterdir()):
        pytest.skip("no saved sessions of the earlier version (they are not in git)")
    target = tmp_path / "legacy"
    shutil.copytree(SAVED_SESSIONS, target)
    return target


@pytest.fixture
def server(settings, fake_engines):
    """A real uvicorn server on a free port, for the event stream and the terminal client."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=0.2)
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not srv.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(5)


def wait_idle(client, sid, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        snap = client.get(f"/api/sessions/{sid}").json()
        if snap["job"] is None and snap["status"] not in ("queued", "running", "stopping"):
            return snap
        time.sleep(0.02)
    raise AssertionError(f"session {sid} still busy: {snap['status']}")
