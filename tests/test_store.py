import json

import pytest
from sqlalchemy import func, select

from storm_server.store.canonical import canonical_url, normalize_text
from storm_server.store.db import Database, model_row
from storm_server.store.evidence import EvidenceCache
from storm_server.store.models import Evidence, LlmCall, Page, Passage, ResearchSession
from storm_server.store.round_table import add_topic_turn, load_round_table, save_round_table

from .conftest import SAVED_SESSIONS, wait_idle


@pytest.mark.parametrize(
    "a, b",
    [
        ("HTTPS://Example.COM:443/a/./b/../c?b=2&a=1&utm_source=x#section", "https://example.com/a/c?a=1&b=2"),
        ("https://example.com", "https://example.com/?"),
        ("https://example.com/p?q=a+b&fbclid=1", "https://example.com/p?q=a%20b"),
        ("https://example.com/%7Euser", "https://example.com/~user"),
        ("https://example.com/caf%c3%a9", "https://example.com/caf%C3%A9"),
        ("https://example.com./x", "https://example.com/x"),
        ("https://bücher.example/x", "https://xn--bcher-kva.example/x"),
    ],
)
def test_same_page(a, b):
    assert canonical_url(a) == canonical_url(b)


@pytest.mark.parametrize(
    "a, b",
    [
        ("https://example.com/Page", "https://example.com/page"),  # paths are case-sensitive
        ("https://example.com/a", "https://example.com/a/"),
        ("https://www.example.com/", "https://example.com/"),
        ("http://example.com/", "https://example.com/"),
        ("https://example.com/a%2Fb", "https://example.com/a/b"),  # an escaped slash is not a slash
        ("https://example.com/p?a=1", "https://example.com/p?a=2"),
        ("https://example.com/p?a=", "https://example.com/p"),  # a blank value is still a parameter
        ("https://example.com/app#/one", "https://example.com/app#/two"),  # hash routes are pages
        ("https://example.com:8443/", "https://example.com/"),
    ],
)
def test_different_pages(a, b):
    assert canonical_url(a) != canonical_url(b)


def test_normalized_text():
    assert normalize_text("  a\n\tb  ") == normalize_text("a b")
    assert normalize_text("cafe\u0301") == normalize_text("café")


def _session(db, sid):
    m = model_row(db, "anthropic-subscription/claude-sonnet-5-5")
    db.add(ResearchSession(id=sid, kind="round_table", strong_model_id=m.id, fast_model_id=m.id, search="keenable", results_per_query=3))
    db.flush()
    add_topic_turn(db, sid, "t")


def test_pages_and_passages_are_shared_and_evidence_is_per_session(tmp_path):
    database = Database(tmp_path / "s.db")
    info = {"url": "https://example.com/a?utm_source=x", "title": "A", "snippets": ["one  passage", "two"], "meta": {"question": "q?", "query": "q"}}
    variant = {**info, "url": "https://EXAMPLE.com/a#intro", "snippets": ["two", "one passage"]}
    other = {**info, "meta": {"question": "another?", "query": "q"}}
    with database.write() as db:
        _session(db, "s1")
        _session(db, "s2")
        c1 = EvidenceCache(db, "s1")
        first = c1.get(info)
        assert c1.get(variant) is first  # same page, same passages (in any order), same question
        assert c1.get(other) is not first  # found for another question: separate evidence
        EvidenceCache(db, "s2").get(info)
    with database.read() as db:
        assert db.scalar(select(func.count()).select_from(Page)) == 1
        assert db.scalar(select(func.count()).select_from(Passage)) == 2
        assert db.scalar(select(func.count()).select_from(Evidence)) == 3
        assert db.scalar(select(Page.url)) == "https://example.com/a?utm_source=x"  # as first found, for the engines


def test_model_calls_are_recorded_with_their_job(client):
    sid = client.post("/api/sessions", json={"mode": "costorm", "topic": "t"}).json()["id"]
    wait_idle(client, sid)
    client.post(f"/api/sessions/{sid}/step")
    wait_idle(client, sid)
    calls = client.get(f"/api/sessions/{sid}/llm-calls").json()
    assert [c["messages"][0]["content"] for c in calls] == ["step prompt 3", "warm start prompt"]
    assert calls[0]["outputs"] == ["Turn 2 [3]"]
    assert (calls[0]["promptTokens"], calls[0]["completionTokens"], calls[0]["cached"]) == (50, 5, False)
    assert calls[0]["model"] == "anthropic-subscription/claude-sonnet-5-5"
    assert calls[0]["job"] != calls[1]["job"]
    with client.app.state.manager.database.read() as db:
        assert db.scalar(select(func.count()).select_from(LlmCall)) == 2


def test_turns_record_what_they_read_and_searched(client):
    sid = client.post("/api/sessions", json={"mode": "costorm", "topic": "t"}).json()["id"]
    wait_idle(client, sid)
    client.post(f"/api/sessions/{sid}/step")
    snap = wait_idle(client, sid)
    turn = snap["turns"][-1]
    assert turn["queries"] == ["q"]  # "q" and "  q " are one query
    assert turn["retrieved"] == 1  # the same finding twice is read once
    assert snap["sources"]["3"]["url"] == "https://example.org/3"


@pytest.mark.skipif(not (SAVED_SESSIONS / "20261123-2222-the-history-of-the-faroese-chain-dance").exists(), reason="no saved session")
def test_round_table_state_survives_the_database_exactly(tmp_path):
    state = json.loads((SAVED_SESSIONS / "20261123-2222-the-history-of-the-faroese-chain-dance" / "session.json").read_text())
    database = Database(tmp_path / "rt.db")
    with database.write() as db:
        _session(db, "x")
        save_round_table(db, "x", state, None, "briefing")
    with database.write() as db:
        save_round_table(db, "x", state, None, "discussion")  # saving again adds nothing
    with database.read() as db:
        back = load_round_table(db, "x")
        evidence = db.scalar(select(func.count()).select_from(Evidence))

    def turn(t):
        return (t["utterance"], t["raw_utterance"], t["role"], t["utterance_type"], t["claim_to_make"] or "",
                [" ".join(q.split()) for q in t["queries"] if q.strip()])

    assert [turn(t) for t in back["conversation_history"]] == [turn(t) for t in state["conversation_history"]]
    assert len(back["warmstart_conv_archive"]) == len(state["warmstart_conv_archive"])
    kb, original = back["knowledge_base"], state["knowledge_base"]
    assert {k: (v["url"], v["snippets"]) for k, v in kb["info_uuid_to_info_dict"].items()} == {
        k: (v["url"], v["snippets"]) for k, v in original["info_uuid_to_info_dict"].items()
    }
    assert {int(k): v for k, v in kb["info_hash_to_uuid_dict"].items()} == {int(k): v for k, v in original["info_hash_to_uuid_dict"].items()}

    def tree(n):
        return (n["name"], sorted(n["content"]), [tree(c) for c in n["children"]])

    assert tree(kb["tree"]) == tree(original["tree"])
    assert [e["role_name"] for e in back["experts"]] == [e["role_name"] for e in state["experts"]]
    found = [i for t in state["conversation_history"] + state["warmstart_conv_archive"] for i in t["raw_retrieved_info"]]
    assert evidence <= len(found) + len(original["info_uuid_to_info_dict"])  # repeats are stored once


def test_renumbering_after_polishing_is_recovered_from_the_text():
    from storm_server.store.article import renumbering

    draft = "# A\n\nx [1] y [2].\n\n# B\n\nz [3] [1]."
    # STORM's polish: a lead citing [3] first, sections reordered, numbers by first appearance.
    polished = "# summary\n\nlead [1].\n\n# B\n\nz [1] [2].\n\n# A\n\nx [2] y [3]."
    assert renumbering(draft, polished) == {3: 1, 1: 2, 2: 3}
    # A section that changed is skipped; the others still say how numbers moved.
    assert renumbering(draft, "# summary\n\nl [2].\n\n# A\n\nx [2] y [1].\n\n# B\n\nchanged.") == {1: 2, 2: 1}
    with pytest.raises(ValueError):  # contradictions are not guessed around
        renumbering(draft, "# A\n\nx [1] y [2].\n\n# B\n\nz [2] [1].")


def test_migrating_keeps_the_rows_of_tables_that_cascade_from_a_rebuilt_table(tmp_path):
    """SQLite rebuilds `session` to add its check constraint; with foreign keys on, dropping the
    old table deleted every document, turn and job. That wiped a real history once."""
    import sqlite3

    from alembic import command

    from storm_server.store.db import alembic_config

    path = tmp_path / "old.db"
    command.upgrade(alembic_config(f"sqlite:///{path}"), "0001")
    old = sqlite3.connect(path)
    old.executescript(
        """
        insert into model(id, provider, name) values (1, 'p', 'm');
        insert into session(id, kind, strong_model_id, fast_model_id, search, results_per_query, created_at)
          values ('s', 'article', 1, 1, 'keenable', 3, 't');
        insert into job(id, session_id, op, started_at) values ('j', 's', 'run', 't');
        insert into document(session_id, job_id, kind, stage, markdown, created_at) values ('s', 'j', 'article', 'final', '# a', 't');
        """
    )
    old.commit()
    old.close()

    Database(path)

    new = sqlite3.connect(path)
    assert new.execute("select count(*) from document").fetchone()[0] == 1
    assert new.execute("select count(*) from job").fetchone()[0] == 1
    assert new.execute("select output_style from session").fetchone()[0] == "article"
    from alembic.script import ScriptDirectory

    head = ScriptDirectory.from_config(alembic_config(f"sqlite:///{path}")).get_current_head()
    assert (tmp_path / f"old.db.bak-0001-before-{head}").exists()
