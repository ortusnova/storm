import pytest

from storm_server import providers
from storm_server.providers import CredentialError, resolve

from .conftest import wait_idle


def test_explicit_provider(fake_engines):
    chosen, model = resolve("anthropic-subscription/claude-opus-5-5")
    assert chosen.id == "anthropic-subscription" and model == "claude-opus-5-5"


def test_bare_names_go_to_the_first_claude_provider_that_is_set_up(fake_engines, monkeypatch):
    assert resolve("claude-sonnet-5-5")[0].id == "anthropic-subscription"
    monkeypatch.setattr(providers.AnthropicSubscription, "available", lambda self: False)
    monkeypatch.setattr(providers.AnthropicApiKey, "available", lambda self: True)
    assert resolve("claude-sonnet-5-5")[0].id == "anthropic-api"


def test_auth_forces_a_claude_provider(fake_engines):
    with pytest.raises(CredentialError, match="Anthropic API is not set up"):
        resolve("claude-sonnet-5-5", auth="api-key")


def test_providers_that_are_not_set_up_are_refused(fake_engines):
    with pytest.raises(CredentialError, match="OpenAI API is not set up"):
        resolve("openai/gpt-5")


def test_listing_falls_back_when_the_provider_cannot_be_reached(fake_engines, monkeypatch):
    def broken(self):
        raise RuntimeError("offline")

    monkeypatch.setattr(providers.AnthropicSubscription, "fetch_models", broken)
    models, error = providers.BY_ID["anthropic-subscription"].models(refresh=True)
    assert [m["id"] for m in models] == list(providers.ANTHROPIC_FALLBACK)
    assert "offline" in error


def test_provider_endpoints(client):
    listed = {p["id"]: p for p in client.get("/api/providers").json()}
    assert listed["anthropic-subscription"]["available"]
    assert [m["id"] for m in listed["anthropic-subscription"]["models"]] == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    assert not listed["openai"]["available"] and listed["openai"]["models"] == []
    assert "OPENAI_API_KEY" in listed["openai"]["setup"]
    config = client.get("/api/config").json()
    assert config["strongModel"] == "agy-acp/gemini-4-neon-high"
    assert config["fastModel"] == "agy-acp/gemini-4-hydrogen-medium"
    health = client.get("/api/health").json()
    assert {"anthropic-subscription", "anthropic-api", "openai", "agy-acp"}.issubset({p["id"] for p in health["providers"]})


def test_sessions_record_the_provider_and_refuse_unusable_models(client):
    r = client.post("/api/sessions", json={"mode": "costorm", "topic": "t", "options": {"fastModel": "claude-haiku-5-5"}})
    sid = r.json()["id"]
    wait_idle(client, sid)
    stored = client.app.state.manager.get(sid).settings
    assert stored["strongModel"] == "agy-acp/gemini-4-neon-high"
    assert stored["fastModel"] == "anthropic-subscription/claude-haiku-5-5"
    r = client.post("/api/sessions", json={"mode": "storm", "topic": "t", "options": {"strongModel": "openai/gpt-5"}})
    assert r.status_code == 400 and "OpenAI API is not set up" in r.json()["detail"]
