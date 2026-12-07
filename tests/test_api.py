import json
import threading
import time

import requests

from storm_server.app import create_app
from storm_server.core import Settings
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from storm_server.store.models import Document, Evidence, Job, Page, Participant, ResearchSession, Turn

from . import fakes
from .conftest import wait_idle


def new_session(client, mode="costorm", topic="Cornish"):
    r = client.post("/api/sessions", json={"mode": mode, "topic": topic})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# --------------------------------------------------------------------------- Co-STORM


def test_round_table_warm_start_then_turns(client):
    sid = new_session(client)
    snap = wait_idle(client, sid)
    assert snap["status"] == "idle"
    assert [t["phase"] for t in snap["turns"]] == ["briefing", "briefing"]
    assert snap["turns"][1]["citations"] == [1, 2]
    assert set(snap["sources"]) == {"1", "2"}
    assert [n["name"] for n in snap["mindMap"]["children"]] == ["Background", "History"]

    assert client.post(f"/api/sessions/{sid}/step").status_code == 202
    snap = wait_idle(client, sid)
    assert snap["turnCount"] == 3
    assert snap["turns"][2]["phase"] == "discussion"
    assert snap["turns"][2]["speaker"] == "moderator"

    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "What about schools?"}).status_code == 202
    snap = wait_idle(client, sid)
    assert [t["speaker"] for t in snap["turns"][3:]] == ["guest", "moderator"]
    assert snap["usage"]["claude-sonnet-5-5"] == {"prompt_tokens": 200, "completion_tokens": 20}


def test_one_job_per_session(client):
    sid = new_session(client)
    wait_idle(client, sid)
    fakes.GATE.clear()
    assert client.post(f"/api/sessions/{sid}/step").status_code == 202
    busy = client.post(f"/api/sessions/{sid}/step")
    assert busy.status_code == 409
    assert busy.json()["job"]["op"] == "step"
    # Another session is not held up.
    other = new_session(client, topic="Manx")
    assert wait_idle(client, other)["status"] == "idle"
    fakes.GATE.set()
    assert wait_idle(client, sid)["turnCount"] == 3


def test_autoplay_stops_after_the_current_turn(client):
    sid = new_session(client)
    wait_idle(client, sid)
    fakes.GATE.clear()
    assert client.post(f"/api/sessions/{sid}/autoplay", json={"turns": 5}).status_code == 202
    time.sleep(0.1)
    assert client.post(f"/api/sessions/{sid}/stop").json() == {"stopping": True}
    assert client.get(f"/api/sessions/{sid}").json()["status"] == "stopping"
    fakes.GATE.set()
    snap = wait_idle(client, sid)
    assert snap["status"] == "idle"
    assert snap["turnCount"] == 3  # the turn in flight finished, no more


def test_report(client, settings):
    sid = new_session(client)
    wait_idle(client, sid)
    assert client.post(f"/api/sessions/{sid}/report").status_code == 202
    snap = wait_idle(client, sid)
    assert snap["report"]["markdown"].startswith("# Report")
    assert snap["report"]["atTurn"] == 2
    assert snap["hasReport"]
    md = client.get(f"/api/sessions/{sid}/report.md")
    assert md.status_code == 200 and "Based on [1]" in md.text
    assert client.get(f"/api/sessions/{sid}/reports/2").json()["atTurn"] == 2
    with client.app.state.manager.database.read() as db:
        document = db.scalar(select(Document).where(Document.session_id == sid))
        # [1] is in the knowledge base, [99] is not: only real citations are recorded.
        assert [(c.number, c.page.canonical_url) for c in document.citations] == [(1, "https://example.org/1")]


def test_wrong_mode_and_bad_input(client):
    sid = new_session(client)
    wait_idle(client, sid)
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "  "}).status_code == 400
    assert client.post(f"/api/sessions/{sid}/autoplay", json={"turns": 50}).status_code == 400
    assert client.post("/api/sessions", json={"mode": "x", "topic": "t"}).status_code == 400
    assert client.get("/api/sessions/nope").status_code == 404
    assert client.get("/api").status_code == 404
    manager = client.app.state.manager
    for bad in ("..", ".hidden", "a/b"):
        try:
            manager.get(bad)
        except Exception as e:  # noqa: BLE001
            assert type(e).__name__ == "NotFound"
        else:
            raise AssertionError(f"{bad!r} was accepted")


def test_job_errors_leave_the_session_usable(client, monkeypatch):
    sid = new_session(client)
    wait_idle(client, sid)

    def broken(self, user_utterance=""):
        raise RuntimeError("search is down")

    monkeypatch.setattr(fakes.FakeCoStormRunner, "step", broken)
    client.post(f"/api/sessions/{sid}/step")
    snap = wait_idle(client, sid)
    assert snap["status"] == "error"
    assert "search is down" in snap["error"]
    monkeypatch.undo()


def test_delete(client, settings):
    sid = new_session(client)
    wait_idle(client, sid)
    assert client.delete(f"/api/sessions/{sid}").status_code == 204
    with client.app.state.manager.database.read() as db:
        assert db.get(ResearchSession, sid) is None
        for table in (Turn, Evidence, Job, Participant):
            assert db.scalar(select(func.count()).select_from(table)) == 0
        assert db.scalar(select(func.count()).select_from(Page)) == 0  # nothing else used them
    assert all(s["id"] != sid for s in client.get("/api/sessions").json())


# --------------------------------------------------------------------------- STORM


def test_article_run(client, fake_engines):
    sid = new_session(client, mode="storm", topic="Cornish")
    snap = wait_idle(client, sid)
    assert snap["status"] == "done"
    assert snap["phase"] == "done"
    assert snap["perspectives"] == ["Basic fact writer: covers the basics", "Historian"]
    assert snap["research"][0]["dialogue"][0]["question"] == "Who?"
    assert snap["outline"].startswith("# History")
    assert snap["draftOutline"] == "# Draft"
    assert snap["article"]["polished"]
    # Polishing renumbered the citations: [1] is now the second source.
    assert snap["article"]["sources"]["1"]["url"] == "https://example.org/2"
    assert snap["article"]["sources"]["2"]["url"] == "https://example.org/1"
    assert snap["hasReport"]
    assert client.get(f"/api/sessions/{sid}/report.md").text.startswith("# summary")
    assert client.post(f"/api/sessions/{sid}/step").status_code == 400
    assert client.post(f"/api/sessions/{sid}/resume").status_code == 400  # already finished


def test_article_resumes_from_the_failed_stage(client, fake_engines):
    fake_engines["options"]["fail_at"] = "article"
    sid = new_session(client, mode="storm")
    snap = wait_idle(client, sid)
    assert snap["status"] == "error"
    assert snap["outline"] is not None and snap["article"] is None

    fake_engines["options"]["fail_at"] = None
    assert client.post(f"/api/sessions/{sid}/resume").status_code == 202
    snap = wait_idle(client, sid)
    assert snap["status"] == "done"
    assert fake_engines["storm_runners"][-1].calls == ["article", "polish"]


# --------------------------------------------------------------------------- saved sessions


def test_sessions_of_the_earlier_version_are_imported(saved_sessions, fake_engines):
    folders = sorted(p.name for p in saved_sessions.iterdir() if p.is_dir())
    with TestClient(create_app(Settings(legacy_sessions_dir=saved_sessions, db_path=saved_sessions.parent / "imported.db"))) as c:
        listed = {s["id"]: s for s in c.get("/api/sessions").json()}
        assert sorted(listed) == folders
        for sid in folders:
            snap = c.get(f"/api/sessions/{sid}").json()
            assert snap["topic"]
            if snap["mode"] == "storm":
                if snap["status"] == "done":
                    assert snap["article"]["polished"] and snap["research"] and snap["outline"]
                continue
            if snap["turnCount"] == 0:
                assert snap["status"] == "interrupted"
                continue
            assert snap["status"] == "idle"
            briefing = [t for t in snap["turns"] if t["phase"] == "briefing"]
            assert briefing and all(t["role"].startswith("Background discussion") for t in briefing)
            known = {int(k) for k in snap["sources"]}
            assert known and all(set(t["citations"]) <= known for t in snap["turns"])
            assert snap["mindMap"]["name"] == "root"
            assert sum(u["prompt_tokens"] for u in snap["usage"].values()) > 0  # the old logs' model calls
    # Imported folders are moved aside, not deleted.
    assert not [p for p in saved_sessions.iterdir() if p.is_dir()]
    assert sorted(p.name for p in (saved_sessions.parent / "legacy.imported").iterdir()) == folders


# --------------------------------------------------------------------------- event stream


def read_events(url, stop_type, timeout=10, after=None):
    events = []
    params = {} if after is None else {"after": after}
    with requests.get(url, params=params, stream=True, timeout=timeout) as r:
        event = {}
        for line in r.iter_lines(decode_unicode=True):
            if line.startswith("id: "):
                event["seq"] = int(line[4:])
            elif line.startswith("event: "):
                event["type"] = line[7:]
            elif line.startswith("data: "):
                event["data"] = json.loads(line[6:])
            elif line == "" and event:
                events.append(event)
                if event["type"] == stop_type:
                    return events
                event = {}
    return events


def test_event_stream_replays_and_follows(server):
    sid = requests.post(f"{server}/api/sessions", json={"mode": "costorm", "topic": "Cornish"}).json()["id"]
    # From the start: replay covers the warm start even if it finished already.
    events = read_events(f"{server}/api/sessions/{sid}/events", "job_end", after=0)
    types = [e["type"] for e in events]
    assert types[0] == "status"
    assert "progress" in types and types.count("turn") == 2 and "mindmap" in types
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)

    # Live: a step published while we listen.
    last = events[-1]["seq"]
    result = {}
    listener = threading.Thread(
        target=lambda: result.setdefault("events", read_events(f"{server}/api/sessions/{sid}/events", "job_end", after=last))
    )
    listener.start()
    time.sleep(0.2)
    requests.post(f"{server}/api/sessions/{sid}/step")
    listener.join(10)
    live = result["events"]
    assert all(e["seq"] > last for e in live)
    turn = next(e for e in live if e["type"] == "turn")
    assert turn["data"]["index"] == 2
    assert live[-1]["data"]["status"] == "idle"


# --------------------------------------------------------------------------- terminal client


def test_terminal_client_chat(server, monkeypatch, capsys):
    from storm_server import cli

    monkeypatch.setattr(cli, "BASE", server)
    lines = iter(["", "What about schools?", "/mindmap", "/report", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    cli.main(["chat", "Cornish"])
    out = capsys.readouterr().out
    assert "It is old [1] and new [2]." in out  # the briefing, followed live
    assert "Turn 2 [3]" in out  # Enter → next turn
    assert "You\nWhat about schools?" in out
    assert "- Discussion" in out  # /mindmap
    assert "report.md" in out
    sessions = requests.get(f"{server}/api/sessions").json()
    assert sessions[0]["turnCount"] == 5


def test_terminal_client_article(server, monkeypatch, capsys):
    from storm_server import cli

    monkeypatch.setattr(cli, "BASE", server)
    cli.main(["article", "Cornish"])
    out = capsys.readouterr().out
    assert "Perspectives: Basic fact writer; Historian" in out
    assert "Article: " in out and "report.md" in out


def test_serve_ctrl_c_closes_open_event_streams_cleanly(tmp_path):
    """SIGINT with open SSE streams exits promptly without CancelledError tracebacks."""
    import os
    import signal
    import socket
    import subprocess
    import sys

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = {
        **os.environ,
        "STORM_PORT": str(port),
        "STORM_DB": str(tmp_path / "storm.db"),
        "STORM_LOG_DIR": str(tmp_path / "log"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "storm_server", "serve", "--no-searxng", "--no-web"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    streams = []
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.time() + 20
        while time.time() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise AssertionError(f"server exited early ({proc.returncode}):\n{out}\n{err}")
            try:
                if requests.get(f"{base}/api/config", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                time.sleep(0.1)
        else:
            raise AssertionError("server did not start in time")

        # Hold two live SSE streams open (just like the web UI does).
        for _ in range(2):
            r = requests.get(f"{base}/api/events", stream=True, timeout=5)
            assert r.status_code == 200
            first_line = next(r.iter_lines(decode_unicode=True))
            assert first_line.startswith("retry:")
            streams.append(r)

        started = time.monotonic()
        proc.send_signal(signal.SIGINT)

        # Both SSE streams should close immediately on SIGINT instead of waiting for timeout_graceful_shutdown.
        for r in streams:
            list(r.iter_lines(decode_unicode=True))
            r.close()
        streams.clear()
        stream_elapsed = time.monotonic() - started

        # Server should finish shutdown and print "Stopped." promptly (well under the 2s graceful timeout).
        out_lines = []
        stopped_elapsed = None
        for line in proc.stdout:
            out_lines.append(line)
            if "Stopped." in line:
                stopped_elapsed = time.monotonic() - started
                break
        out = "".join(out_lines) + proc.stdout.read()
        err = proc.stderr.read()
        proc.wait(timeout=10)

        assert proc.returncode == 0, f"stdout:\n{out}\nstderr:\n{err}"
        assert stream_elapsed < 1.0, f"SSE streams took {stream_elapsed:.2f}s to close\n{err}"
        assert stopped_elapsed is not None and stopped_elapsed < 1.5, (
            f"shutdown took {stopped_elapsed}s, likely hit timeout_graceful_shutdown\nstdout:\n{out}\nstderr:\n{err}"
        )
        assert "CancelledError" not in err
        assert "timeout graceful shutdown exceeded" not in err
        assert "Exception in ASGI application" not in err
    finally:
        for r in streams:
            r.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
