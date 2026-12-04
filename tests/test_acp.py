"""Tests for the ACP stdio JSON-RPC client (`storm_server/acp_lm.py`) and `AcpProvider`."""

import sys
import textwrap

from storm_server import acp_lm, providers


FAKE_ACP_SERVER = textwrap.dedent(
    """\
    import json, sys

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        mid = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            out = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1, "agentInfo": {"name": "FakeACP"}}}
        elif method == "session/new":
            out = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "sessionId": "sess-1",
                    "models": {
                        "currentModelId": "model-a",
                        "availableModels": [
                            {"modelId": "model-a", "name": "Model A"},
                            {"modelId": "model-b", "name": "Model B"},
                        ],
                    },
                },
            }
        elif method == "session/set_model":
            out = {"jsonrpc": "2.0", "id": mid, "result": {}}
        elif method == "session/prompt":
            sid = msg["params"]["sessionId"]
            text = msg["params"]["prompt"][0]["text"]
            # Also exercise server-to-client permission request handling (must be declined safely).
            sys.stdout.write(json.dumps({
                "jsonrpc": "2.0",
                "id": "perm-1",
                "method": "session/request_permission",
                "params": {"sessionId": sid, "toolCall": {"title": "run_shell"}},
            }) + "\\n")
            sys.stdout.flush()
            perm_reply = json.loads(sys.stdin.readline())
            assert perm_reply["result"]["outcome"]["outcome"] == "cancelled"

            for chunk in ["Echo: ", text[:40]]:
                sys.stdout.write(json.dumps({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}},
                    },
                }) + "\\n")
                sys.stdout.flush()
            out = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {"stopReason": "end_turn", "usage": {"inputTokens": 12, "outputTokens": 7}},
            }
        elif method == "session/close":
            out = {"jsonrpc": "2.0", "id": mid, "result": {}}
        else:
            out = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "not found"}}
        sys.stdout.write(json.dumps(out) + "\\n")
        sys.stdout.flush()
    """
)


def test_acp_list_models_and_prompt(tmp_path):
    script = tmp_path / "fake_acp.py"
    script.write_text(FAKE_ACP_SERVER)
    cmd = [sys.executable, str(script)]

    models = acp_lm.list_acp_models(cmd)
    assert [m["id"] for m in models] == ["model-a", "model-b"]

    lm = acp_lm.AcpModel(command=cmd, model="model-b", use_cache=False)
    reply = lm(messages=[{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Hello ACP"}])
    assert len(reply) == 1
    assert reply[0].startswith("Echo: ")
    assert "Be brief." in reply[0]

    usage = lm.get_usage_and_reset()
    assert usage["model-b"] == {"prompt_tokens": 12, "completion_tokens": 7}

    # Verify AcpProvider wraps it cleanly.
    prov = providers.AcpProvider("fake-acp", "Fake ACP", cmd)
    assert prov.available()
    listed, err = prov.models(refresh=True)
    assert err is None
    assert [m["id"] for m in listed] == ["model-a", "model-b"]
