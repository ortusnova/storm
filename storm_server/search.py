"""Web search for the engines: search providers and the retriever both engines call.

A provider searches (results with a short query-relevant snippet) and reads pages (their
main text). The retriever cleans up the queries the models write, searches, reads the
top pages, and keeps the snippet plus the passages of each page most relevant to the
query. Adding a provider means adding a class to SEARCH_PROVIDERS.
"""

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple, Union

import dspy
import numpy as np
import requests
import trafilatura

log = logging.getLogger("storm")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) STORM-research/1.0"
APP_NAME = "STORM (local research)"


class SearchUnavailable(Exception):
    """The search provider cannot be used at all (no credits, bad key, not running)."""


# --------------------------------------------------------------------------- providers


class SearchProvider:
    id = ""
    label = ""
    setup = ""
    #: Searches sent at once across all sessions, and the gap between two of them.
    parallel = 2
    spacing_s = 0.4

    def __init__(self):
        self._slots = threading.BoundedSemaphore(self.parallel)
        self._spacing_lock = threading.Lock()
        self._next_slot = 0.0

    def available(self) -> bool:
        raise NotImplementedError

    def detail(self) -> str:
        return ""

    def search(self, query: str, k: int) -> Tuple[List[dict], List[list]]:
        """([{url, title, snippet}], [[engine, problem], …])."""
        raise NotImplementedError

    def read(self, urls: List[str]) -> Dict[str, str]:
        """The main text of each page that could be read, keyed by the URL as given."""
        raise NotImplementedError

    def throttled(self, call):
        with self._slots:
            with self._spacing_lock:
                now = time.monotonic()
                start = max(now, self._next_slot)
                self._next_slot = start + self.spacing_s
            if start > now:
                time.sleep(start - now)
            return call()

    def describe(self) -> dict:
        return {"id": self.id, "label": self.label, "available": self.available(), "setup": self.setup, "detail": self.detail()}


class KeenableSearch(SearchProvider):
    id = "keenable"
    label = "Keenable"
    setup = "Works without a key (1,000 searches an hour per IP); set KEENABLE_API_KEY for your own limits."
    base = "https://api.keenable.ai"
    parallel = 4
    spacing_s = 0.12

    def __init__(self):
        super().__init__()
        self.session = requests.Session()

    @property
    def key(self) -> Optional[str]:
        return os.getenv("KEENABLE_API_KEY") or None

    def available(self) -> bool:
        return True

    def detail(self) -> str:
        return "with your API key" if self.key else "without a key (shared hourly limit)"

    def _headers(self) -> dict:
        if self.key:
            return {"X-API-Key": self.key, "X-Keenable-Title": APP_NAME}
        return {"X-Keenable-Title": APP_NAME}

    def _post(self, path: str, body: dict, timeout: float = 30) -> dict:
        for attempt in range(4):
            r = self.session.post(f"{self.base}{path}", json=body, headers=self._headers(), timeout=(5, timeout))
            if r.status_code == 429 and attempt < 3:
                time.sleep(min(float(r.headers.get("Retry-After") or 2), 30))
                continue
            if r.status_code >= 500 and attempt < 3:
                time.sleep(1 + attempt)
                continue
            if r.status_code in (401, 402, 403):
                try:
                    message = r.json().get("message") or r.text
                except ValueError:
                    message = r.text
                raise SearchUnavailable(f"Keenable refused the request ({r.status_code}): {message}")
            r.raise_for_status()
            return r.json()
        r.raise_for_status()
        return r.json()

    def search(self, query, k):
        path = "/v1/search" if self.key else "/v1/search/public"
        data = self.throttled(lambda: self._post(path, {"query": query, "max_results": k}))
        hits = [
            {"url": r["url"], "title": r.get("title", ""), "snippet": r.get("snippet") or r.get("description") or ""}
            for r in data.get("results", [])
        ]
        return hits, []

    def read(self, urls):
        if not urls:
            return {}
        content = {"max_chars": 30000}
        if self.key:
            data = self.throttled(lambda: self._post("/v1/fetch", {"urls": urls[:20], "content": content}, timeout=60))
            results = data.get("results", [])
        else:
            # The keyless fetch reads one page per call.
            results = []
            for url in urls:
                try:
                    results += self.throttled(
                        lambda: self._post("/v1/fetch/public", {"urls": [url], "content": content}, timeout=60)
                    ).get("results", [])
                except requests.RequestException:
                    continue
        return {r["url"]: r["content"] for r in results if r.get("content") and not r.get("error")}


class SearXNGSearch(SearchProvider):
    id = "searxng"
    label = "SearXNG"
    setup = "Start it with `./storm serve` (podman), or point SEARXNG_URL at a running SearXNG."
    parallel = 2
    spacing_s = 0.4

    def __init__(self):
        super().__init__()
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._health = (0.0, False)

    @property
    def url(self) -> str:
        return os.getenv("SEARXNG_URL", "http://127.0.0.1:8888").rstrip("/")

    def available(self) -> bool:
        checked, ok = self._health
        if time.time() - checked > 30:
            try:
                ok = requests.get(self.url + "/healthz", timeout=1.5).status_code == 200
            except requests.RequestException:
                ok = False
            self._health = (time.time(), ok)
        return ok

    def detail(self) -> str:
        return self.url

    def search(self, query, k):
        def call():
            r = self.session.get(self.url + "/search", params={"q": query, "format": "json"}, timeout=10)
            r.raise_for_status()
            return r.json()

        try:
            data = self.throttled(call)
        except requests.ConnectionError as e:
            raise SearchUnavailable(f"SearXNG is not reachable at {self.url}.") from e
        hits = [{"url": h["url"], "title": h.get("title", ""), "snippet": h.get("content", "")} for h in data.get("results", [])]
        return hits[:k], data.get("unresponsive_engines") or []

    def _read_one(self, url: str) -> str:
        try:
            r = self.session.get(url, timeout=10)
            if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
                return ""
            return trafilatura.extract(r.text, include_comments=False, include_tables=False) or ""
        except Exception:
            return ""

    def read(self, urls):
        if not urls:
            return {}
        with ThreadPoolExecutor(max_workers=len(urls)) as pool:
            texts = list(pool.map(self._read_one, urls))
        return {u: t for u, t in zip(urls, texts) if t}


SEARCH_PROVIDERS: List[SearchProvider] = [KeenableSearch(), SearXNGSearch()]
SEARCH_BY_ID = {p.id: p for p in SEARCH_PROVIDERS}


def default_search() -> str:
    return os.getenv("STORM_SEARCH", "keenable")


def search_provider(provider_id: Optional[str]) -> SearchProvider:
    provider_id = provider_id or default_search()
    if provider_id not in SEARCH_BY_ID:
        raise SearchUnavailable(f"Unknown search provider {provider_id!r}.")
    return SEARCH_BY_ID[provider_id]


def describe_search() -> list:
    with ThreadPoolExecutor(max_workers=len(SEARCH_PROVIDERS)) as pool:
        return list(pool.map(lambda p: p.describe(), SEARCH_PROVIDERS))


# --------------------------------------------------------------------------- the retriever

#: Lines of model output that are not search queries: upstream splits the model's reply
#: into lines and searches each, preamble included ("Here are the queries I would type…").
_NOT_A_QUERY = re.compile(r"(:\s*$)|^(here (are|is)|i (don't|do not|can't|cannot|would)|sure\b|note:)", re.I)
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")


def clean_queries(queries: List[str]) -> List[str]:
    out = []
    for query in queries:
        query = _LIST_MARKER.sub("", query or "").strip().strip('"').strip("'").strip("`").strip()
        if not query or len(query.split()) > 16 or _NOT_A_QUERY.search(query):
            continue
        if query not in out:
            out.append(query)
    return out


def _chunk(text: str, words_per_chunk: int = 140) -> List[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    chunks, cur, cur_len = [], [], 0
    for p in paragraphs:
        n = len(p.split())
        if cur and cur_len + n > words_per_chunk:
            chunks.append(" ".join(cur))
            cur, cur_len = [], 0
        cur.append(p)
        cur_len += n
    if cur:
        chunks.append(" ".join(cur))
    return [c for c in chunks if len(c.split()) >= 20]


class SearchProblem:
    """What went wrong with searching during a job, for the session to report."""

    def __init__(self):
        self.lock = threading.Lock()
        self.searches = 0
        self.empty = 0
        self.blocked: dict = {}

    def record(self, results: int, unresponsive: list):
        with self.lock:
            self.searches += 1
            if results == 0:
                self.empty += 1
            for engine, reason in unresponsive or []:
                self.blocked[engine] = reason

    def summary(self) -> Optional[str]:
        with self.lock:
            if not self.searches or not self.empty:
                return None
            blocked = ", ".join(f"{e} ({r})" for e, r in sorted(self.blocked.items()))
            text = f"{self.empty} of {self.searches} searches found nothing."
            if blocked:
                text += f" Refused or failed: {blocked}."
            return text

    def all_failed(self) -> bool:
        with self.lock:
            return self.searches > 0 and self.empty == self.searches


class WebSearchRM(dspy.Retrieve):
    """Search, read the top pages, keep the passages most relevant to the query."""

    def __init__(self, provider: SearchProvider, encoder, k: int = 6, passages_per_page: int = 3, on_problem=None):
        super().__init__(k=k)
        self.provider = provider
        self.encoder = encoder
        self.passages_per_page = passages_per_page
        self.usage = 0
        self.problem = SearchProblem()
        #: Called with a short text when a search finds nothing.
        self.on_problem = on_problem

    def get_usage_and_reset(self):
        usage, self.usage = self.usage, 0
        return {self.provider.label: usage}

    def _best_passages(self, query: str, text: str) -> List[str]:
        chunks = _chunk(text)
        if not chunks:
            return []
        q = self.encoder.encode(query)
        c = self.encoder.encode(chunks)
        order = np.argsort(-(c @ q))
        return [chunks[i] for i in order[: self.passages_per_page]]

    def _report(self, text: str):
        if self.on_problem:
            self.on_problem(text)

    def forward(self, query_or_queries: Union[str, List[str]], exclude_urls: List[str] = []):
        queries = [query_or_queries] if isinstance(query_or_queries, str) else query_or_queries
        queries = clean_queries(queries)
        self.usage += len(queries)
        out = []
        for query in queries:
            try:
                hits, unresponsive = self.provider.search(query, self.k)
            except SearchUnavailable as e:
                self.problem.record(0, [[self.provider.label, str(e)]])
                self._report(str(e))
                continue
            except Exception as e:  # noqa: BLE001 - one failed search must not end the turn
                log.error("%s search failed (%s): %s", self.provider.label, query, e)
                self.problem.record(0, [[self.provider.label, f"{type(e).__name__}: {e}"]])
                self._report(self.problem.summary() or str(e))
                continue
            hits = [h for h in hits if h["url"] not in exclude_urls][: self.k]
            self.problem.record(len(hits), unresponsive)
            if not hits:
                self._report(self.problem.summary() or "A search found nothing.")
                continue
            try:
                pages = self.provider.read([h["url"] for h in hits])
            except Exception as e:  # noqa: BLE001 - the snippets are still worth having
                log.warning("%s could not read pages for %r: %s", self.provider.label, query, e)
                pages = {}
            for hit in hits:
                passages = []
                if hit["snippet"]:
                    passages.append(hit["snippet"])
                page = pages.get(hit["url"])
                if page:
                    passages += [p for p in self._best_passages(query, page) if p not in passages]
                if not passages:
                    continue
                out.append(
                    {
                        "url": hit["url"],
                        "title": hit["title"],
                        "description": (hit["snippet"] or passages[0])[:300],
                        "snippets": passages,
                    }
                )
        return out
