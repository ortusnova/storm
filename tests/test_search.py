import numpy as np
import pytest

from storm_server import search
from storm_server.search import KeenableSearch, SearchProblem, SearchProvider, SearchUnavailable, WebSearchRM, clean_queries

from .conftest import wait_idle


def test_preamble_lines_are_not_searched():
    raw = [
        "Here are the queries I would type into the Google search box to answer your question:",
        "",
        "architecture decision records ADR origin Michael Nygard",
        '1. "ArchUnit layered rules"',
        "- fitness functions",
        "I don't have a live search tool in this conversation, so I can't run these queries myself.",
        "fitness functions",
    ]
    assert clean_queries(raw) == ["architecture decision records ADR origin Michael Nygard", "ArchUnit layered rules", "fitness functions"]


def test_search_problem_summary():
    problem = SearchProblem()
    assert problem.summary() is None
    problem.record(5, [])
    assert problem.summary() is None
    problem.record(0, [["duckduckgo", "access denied"], ["google cse", "too many requests"]])
    assert problem.summary() == (
        "1 of 2 searches found nothing. Refused or failed: duckduckgo (access denied), google cse (too many requests)."
    )
    assert not problem.all_failed()


# --------------------------------------------------------------------------- the retriever


class WordEncoder:
    """Scores a passage by how many words it shares with the query."""

    def encode(self, texts):
        vocab = ["adr", "decision", "record", "cooking", "weather"]
        def vec(t):
            words = t.lower().split()
            return np.array([sum(w.startswith(v) for w in words) for v in vocab], dtype=float)
        return vec(texts) if isinstance(texts, str) else np.array([vec(t) for t in texts])


class FakeSearch(SearchProvider):
    id, label = "fake", "Fake"
    spacing_s = 0

    def __init__(self, hits=None, pages=None, unresponsive=None, fail=None):
        super().__init__()
        self.hits, self.pages, self.unresponsive, self.fail = hits or [], pages or {}, unresponsive or [], fail
        self.queries, self.read_calls = [], []

    def available(self):
        return True

    def search(self, query, k):
        if self.fail:
            raise self.fail
        self.queries.append(query)
        return self.hits, self.unresponsive

    def read(self, urls):
        self.read_calls.append(urls)
        return {u: self.pages[u] for u in urls if u in self.pages}


def para(words):
    """One passage: long enough that the chunker keeps it on its own (140 words)."""
    return " ".join(words for _ in range(150 // len(words.split()) + 1))


def test_retriever_keeps_the_snippet_and_the_most_relevant_passages():
    page = "\n\n".join([para("cooking"), para("decision record adr"), para("weather"), para("decision")])
    provider = FakeSearch(
        hits=[
            {"url": "https://a", "title": "A", "snippet": "An ADR is a short document."},
            {"url": "https://b", "title": "B", "snippet": ""},
            {"url": "https://skip", "title": "S", "snippet": "excluded"},
        ],
        pages={"https://a": page},
    )
    rm = WebSearchRM(provider, WordEncoder(), k=5, passages_per_page=2)
    out = rm.forward(["Here are some queries:", "adr decision record"], exclude_urls=["https://skip"])
    assert provider.queries == ["adr decision record"]
    assert provider.read_calls == [["https://a", "https://b"]]
    assert [o["url"] for o in out] == ["https://a"]  # B has neither a snippet nor a readable page
    snippets = out[0]["snippets"]
    assert snippets[0] == "An ADR is a short document."
    assert snippets[1].startswith("decision record adr")
    assert len(snippets) == 3
    assert rm.get_usage_and_reset() == {"Fake": 1}


def test_retriever_reports_empty_and_failed_searches():
    seen = []
    empty = WebSearchRM(FakeSearch(unresponsive=[["duckduckgo", "access denied"]]), WordEncoder(), on_problem=seen.append)
    assert empty.forward("adr") == []
    assert "duckduckgo (access denied)" in seen[-1]
    broken = WebSearchRM(FakeSearch(fail=SearchUnavailable("Keenable refused the request (402): out of credits")), WordEncoder(), on_problem=seen.append)
    assert broken.forward("adr") == []
    assert seen[-1].startswith("Keenable refused")
    assert broken.problem.all_failed()


# --------------------------------------------------------------------------- Keenable over HTTP


class FakeResponse:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers, self.text = status, body, headers or {}, str(body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeHTTP:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json, headers))
        return self.responses.pop(0)


def test_keenable_with_a_key(monkeypatch):
    monkeypatch.setenv("KEENABLE_API_KEY", "k-123")
    k = KeenableSearch()
    k.spacing_s = 0
    k.session = FakeHTTP(
        FakeResponse(200, {"results": [{"url": "https://a", "title": "A", "snippet": "s", "description": ""}]}),
        FakeResponse(200, {"results": [{"url": "https://a", "content": "page"}, {"url": "https://b", "error": {"status": 404}}]}),
    )
    assert k.search("q", 6) == ([{"url": "https://a", "title": "A", "snippet": "s"}], [])
    assert k.read(["https://a", "https://b"]) == {"https://a": "page"}
    (search_url, body, headers), (fetch_url, fetch_body, _) = k.session.calls
    assert search_url.endswith("/v1/search") and body == {"query": "q", "max_results": 6}
    assert headers["X-API-Key"] == "k-123"
    assert fetch_url.endswith("/v1/fetch") and fetch_body["urls"] == ["https://a", "https://b"]


def test_keenable_without_a_key_uses_the_public_paths(monkeypatch):
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    k = KeenableSearch()
    k.spacing_s = 0
    k.session = FakeHTTP(
        FakeResponse(200, {"results": []}),
        FakeResponse(200, {"results": [{"url": "https://a", "content": "A"}]}),
        FakeResponse(200, {"results": [{"url": "https://b", "content": "B"}]}),
    )
    k.search("q", 3)
    assert k.read(["https://a", "https://b"]) == {"https://a": "A", "https://b": "B"}
    urls = [c[0] for c in k.session.calls]
    assert urls[0].endswith("/v1/search/public")
    assert all(u.endswith("/v1/fetch/public") for u in urls[1:])
    assert all("X-API-Key" not in c[2] and c[2]["X-Keenable-Title"] for c in k.session.calls)


def test_keenable_retries_rate_limits_and_stops_on_billing(monkeypatch):
    monkeypatch.setenv("KEENABLE_API_KEY", "k")
    monkeypatch.setattr(search.time, "sleep", lambda s: None)
    k = KeenableSearch()
    k.spacing_s = 0
    k.session = FakeHTTP(FakeResponse(429, {}, {"Retry-After": "1"}), FakeResponse(200, {"results": []}))
    assert k.search("q", 3) == ([], [])
    k.session = FakeHTTP(FakeResponse(402, {"message": "Out of credits"}))
    with pytest.raises(SearchUnavailable, match="402"):
        k.search("q", 3)


# --------------------------------------------------------------------------- sessions


def test_sessions_record_their_search_provider(client):
    sid = client.post("/api/sessions", json={"mode": "costorm", "topic": "t"}).json()["id"]
    wait_idle(client, sid)
    assert client.app.state.manager.get(sid).settings["search"] == "keenable"
    r = client.post("/api/sessions", json={"mode": "costorm", "topic": "t", "options": {"search": "nope"}})
    assert r.status_code == 400
    listed = {p["id"]: p for p in client.get("/api/search-providers").json()}
    assert listed["keenable"]["available"] and not listed["searxng"]["available"]
    assert client.get("/api/config").json()["search"] == "keenable"


def test_article_with_no_sources_fails_and_research_is_redone(client, fake_engines):
    fake_engines["options"]["no_sources"] = True
    sid = client.post("/api/sessions", json={"mode": "storm", "topic": "t"}).json()["id"]
    snap = wait_idle(client, sid)
    assert snap["status"] == "error"
    assert "no sources" in snap["error"]
    assert snap["outline"] is None  # nothing was written from nothing

    fake_engines["options"]["no_sources"] = False
    client.post(f"/api/sessions/{sid}/resume")
    snap = wait_idle(client, sid)
    assert snap["status"] == "done"
    assert fake_engines["storm_runners"][-1].calls[0] == "research"


def test_search_warnings_reach_the_session(client, monkeypatch):
    from . import fakes

    sid = client.post("/api/sessions", json={"mode": "costorm", "topic": "t"}).json()["id"]
    wait_idle(client, sid)
    session = client.app.state.manager.get(sid)
    session.rm = WebSearchRM(FakeSearch(unresponsive=[["duckduckgo", "access denied"]]), WordEncoder(), on_problem=session.warn)
    step = fakes.FakeCoStormRunner.step

    def step_with_a_search(self, user_utterance=""):
        session.rm.forward("adr")
        return step(self, user_utterance)

    monkeypatch.setattr(fakes.FakeCoStormRunner, "step", step_with_a_search)
    client.post(f"/api/sessions/{sid}/step")
    snap = wait_idle(client, sid)
    assert snap["status"] == "idle"
    assert "duckduckgo (access denied)" in snap["warning"]


def test_redoing_research_discards_what_was_built_on_the_old_research(client, fake_engines):
    from storm_server.store.models import Document

    fake_engines["options"]["no_sources"] = True
    sid = client.post("/api/sessions", json={"mode": "storm", "topic": "t"}).json()["id"]
    wait_idle(client, sid)
    with client.app.state.manager.database.write() as db:
        db.add(Document(session_id=sid, kind="outline", stage="final", markdown="# STALE"))

    fake_engines["options"]["no_sources"] = False
    client.post(f"/api/sessions/{sid}/resume")
    snap = wait_idle(client, sid)
    assert snap["status"] == "done"
    assert "STALE" not in snap["outline"]
    assert fake_engines["storm_runners"][-1].calls == ["research", "outline", "article", "polish"]
