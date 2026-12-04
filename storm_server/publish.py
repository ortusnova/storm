"""Publishing a document's visual version as a page on Cloudflare Pages.

The page is a single self-contained HTML file (publish/template.html) at an unguessable
path, /r/<slug>/. What goes into it: the public title, the question if the owner chose to
show it, the visual blocks with each subsection's own text, and each cited source's title
and URL. Prompts, search queries, model calls, session ids and the page excerpts the app
keeps are never included.

A Pages deployment replaces the whole site, so a deploy is always made from every live
page (kept in the `publication` table, as published). Unpublishing is a deploy without the
page, plus deleting the older deployments, which stay reachable at their own addresses.

Cloudflare's "Direct Upload" has four steps (the same ones `wrangler pages deploy` takes):
an upload token, a check of which files it lacks, the upload of those, and a deployment
that names every file by its hash. A wrong hash is accepted and then serves 404s, so a
deploy is only reported as done once the page itself has been fetched.
"""

import base64
import html as htmllib
import json
import logging
import mimetypes
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

import requests
from blake3 import blake3
from sqlalchemy import select

from .store.db import Database
from .store.models import Publication, now

log = logging.getLogger("storm")

HERE = Path(__file__).resolve().parent / "publish"
API = "https://api.cloudflare.com/client/v4"
DEFAULT_PROJECT = "storm-shares"
PRODUCTION_BRANCH = "main"
PROJECT_NOT_FOUND = 8000007
#: Cloudflare's codes for a missing, malformed or insufficient token.
AUTH_CODES = (9106, 9109, 10000, 6003, 6111)
#: Files that travel as fields of the deployment request, not as uploaded assets.
NOT_ASSETS = ("_headers", "_redirects", "_routes.json", "_worker.js")
UPLOAD_BATCH_BYTES = 40 * 1024 * 1024

SETUP = (
    "Publishing needs a Cloudflare account. Create an API token with the permission "
    "Account → Cloudflare Pages → Edit, then set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN "
    "(environment or secrets.toml) and restart the server."
)


class PublishError(Exception):
    def __init__(self, message: str, status: int = 0, codes: Optional[List[int]] = None):
        super().__init__(message)
        self.status = status
        self.codes = codes or []


# --------------------------------------------------------------------------- configuration


@dataclass
class PagesConfig:
    account_id: str
    token: str
    project: str = DEFAULT_PROJECT
    #: Where pages are served when that is not the project's pages.dev address (a custom domain).
    base_url: Optional[str] = None

    @staticmethod
    def from_env() -> Optional["PagesConfig"]:
        account = os.getenv("CLOUDFLARE_ACCOUNT_ID")
        token = os.getenv("CLOUDFLARE_API_TOKEN") or os.getenv("CLOUDFLARE_PAGES_API_KEY")
        if not account or not token:
            return None
        base = (os.getenv("STORM_PUBLISH_BASE_URL") or "").strip().rstrip("/") or None
        return PagesConfig(account, token, os.getenv("STORM_PAGES_PROJECT") or DEFAULT_PROJECT, base)


def status() -> dict:
    """What the UIs need to know before offering to publish."""
    config = PagesConfig.from_env()
    return {
        "configured": config is not None,
        "project": config.project if config else None,
        "customDomain": config.base_url if config else None,
        "setup": SETUP,
    }


# --------------------------------------------------------------------------- the page


def model_name(spec: str) -> str:
    """anthropic-subscription/claude-sonnet-5-5 -> Claude Sonnet 5.5"""
    words = spec.split("/")[-1].split("-")
    version = ".".join(w for w in words if w.isdigit())
    return " ".join([w.capitalize() for w in words if not w.isdigit()] + ([version] if version else []))


def suggest_title(topic: str, drawn: dict) -> str:
    """A topic that reads as a title is one. A topic written as a paragraph is a prompt: use the model's own
    title for the document, or failing that the opening gist, cut at a clause."""
    topic = " ".join(topic.split()).rstrip("?.! ")
    if topic and len(topic) <= 80:
        return topic
    if drawn.get("title"):
        return drawn["title"]
    gist = drawn["sections"][0]["gist"] if drawn.get("sections") else ""
    first = re.split(r"(?<=[.!?])\s", " ".join(gist.split()), maxsplit=1)[0].rstrip(".")
    if len(first) > 90:
        clause = max(first.rfind(sep, 30, 90) for sep in (",", ";", ":"))
        first = first[:clause] if clause > 0 else first[:87].rsplit(" ", 1)[0] + "…"
    return first or "Research article"


def cited_numbers(sections: List[dict]) -> set:
    """Every source number a page cites, in blocks and in the subsections' own text."""
    found = set()

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "cites" and isinstance(item, list):
                    found.update(n for n in item if isinstance(n, int))
                elif key == "cite" and isinstance(item, int) and item:
                    found.add(item)
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for section in sections:
        for block in section["blocks"]:
            walk(block["data"])
            found.update(int(n) for n in re.findall(r"\[(\d+)\]", block.get("original", "")))
    return found


def public_sources(sources: Dict[int, dict], wanted: set) -> Dict[str, dict]:
    """Title and link of each cited source, and nothing else. Only web links are kept."""
    out = {}
    for number in sorted(wanted):
        source = sources.get(number)
        if not source:
            continue
        url = source.get("url") or ""
        out[str(number)] = {
            "title": " ".join(str(source.get("title") or url).split())[:300],
            "url": url if re.match(r"https?://", url, re.I) else "",
        }
    return out


def _json_for_script(data: dict) -> str:
    """JSON that cannot end its script element or open an HTML comment."""
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def render_page(
    *,
    title: str,
    topic: str,
    show_question: bool,
    visual: dict,
    sources: Dict[int, dict],
    published: Optional[str] = None,
    updated: Optional[str] = None,
) -> str:
    """The standalone page for a visual version (read.visual's shape)."""
    sections = [
        {
            "title": s["title"],
            "gist": s["gist"],
            "blocks": [{k: b[k] for k in ("subsection", "format", "why", "data", "original")} for b in s["blocks"]],
        }
        for s in visual["sections"]
    ]
    title = " ".join(title.split())[:200] or "Research article"
    deck = sections[0]["gist"] if sections else ""
    data = {
        "title": title,
        "topic": " ".join(topic.split()) if show_question else "",
        "deck": deck,
        "published": published or datetime.now().strftime("%B %-d, %Y"),
        "updated": updated or "",
        "model": model_name(visual["model"]),
        "sources": public_sources(sources, cited_numbers(sections)),
        "sections": sections,
    }
    description = deck if len(deck) <= 200 else deck[:197].rsplit(" ", 1)[0] + "…"
    dagre = (HERE / "dagre.min.js").read_text()
    legal = (HERE / "dagre.LICENSE.txt").read_text().strip().replace("*/", "* /")
    values = {
        "TITLE": htmllib.escape(title),
        "DESCRIPTION": htmllib.escape(description),
        "DAGRE": f"/* dagre, MIT\n{legal}\n*/\n{dagre}".replace("</script", "<\\/script"),
        "DATA": _json_for_script(data),
    }
    # One pass, so nothing inserted can be mistaken for a placeholder.
    return re.sub(r"__(TITLE|DESCRIPTION|DAGRE|DATA)__", lambda m: values[m.group(1)], (HERE / "template.html").read_text())


# --------------------------------------------------------------------------- the site

HEADERS = """/*
  X-Robots-Tag: noindex, nofollow
  Referrer-Policy: no-referrer
  X-Content-Type-Options: nosniff
  X-Frame-Options: DENY
/r/*
  Cache-Control: no-store
"""

ROBOTS = "User-agent: *\nDisallow: /\n"

#: Without a 404.html, Pages treats the site as a single-page app and answers every unknown path with the root page
#: and a 200, so an unpublished page would still "load".
NOT_FOUND = """<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex, nofollow">
<title>Not found</title><body style="font:16px system-ui;max-width:32rem;margin:20vh auto;padding:0 1rem;color:#444">
<p>This page does not exist (any more).</p>
"""

#: What a taken-down address serves. It stays in every later deployment: see Publication.live.
TOMBSTONE = """<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex, nofollow">
<title>Taken down</title><body style="font:16px system-ui;max-width:32rem;margin:20vh auto;padding:0 1rem;color:#444">
<p>The owner has taken this page down.</p>
"""

INDEX = """<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex, nofollow">
<title>STORM</title><body style="font:16px system-ui;max-width:32rem;margin:20vh auto;padding:0 1rem;color:#444">
<p>Nothing is listed here. Pages are shared by their link.</p>
"""


def build_site(pages: Dict[str, str]) -> Dict[str, bytes]:
    """Every file of the site: slug -> page html in, path -> bytes out."""
    files = {
        "index.html": INDEX.encode(),
        "404.html": NOT_FOUND.encode(),
        "robots.txt": ROBOTS.encode(),
        "_headers": HEADERS.encode(),
    }
    for slug, html in pages.items():
        files[f"r/{slug}/index.html"] = html.encode()
    return files


# --------------------------------------------------------------------------- Cloudflare Pages


def file_hash(data: bytes, path: str) -> str:
    """Pages' key for a file: blake3 of the base64 text plus the extension, first 32 hex digits."""
    extension = os.path.splitext(path)[1][1:]
    return blake3(base64.b64encode(data) + extension.encode()).hexdigest()[:32]


class CloudflarePages:
    def __init__(self, config: PagesConfig, http=None, sleep: Callable[[float], None] = time.sleep):
        self.config = config
        self.http = http or requests.Session()
        self.sleep = sleep
        self._subdomain: Optional[str] = None

    # -- plumbing ---------------------------------------------------------

    def _project(self) -> str:
        return f"/accounts/{self.config.account_id}/pages/projects/{self.config.project}"

    def _call(self, method: str, path: str, jwt: Optional[str] = None, retries: int = 3, **kwargs):
        headers = {"Authorization": f"Bearer {jwt or self.config.token}"}
        for attempt in range(retries):
            try:
                response = self.http.request(method, API + path, headers=headers, timeout=120, **kwargs)
            except requests.RequestException as e:
                if attempt + 1 == retries:
                    raise PublishError(f"Could not reach Cloudflare: {e}") from None
                self.sleep(2**attempt)
                continue
            if response.status_code in (502, 503, 504) and attempt + 1 < retries:
                self.sleep(2**attempt)
                continue
            break
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 400 or body.get("success") is False:
            errors = body.get("errors") or []
            detail = "; ".join(f"{e.get('message')} (code {e.get('code')})" for e in errors) or response.text[:200]
            if response.status_code in (401, 403) or any(e.get("code") in AUTH_CODES for e in errors):
                detail += (
                    ". Check CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN: the token needs the permission "
                    "Account → Cloudflare Pages → Edit, for this account."
                )
            raise PublishError(f"Cloudflare {method} {path.split('?')[0]}: HTTP {response.status_code}: {detail}", response.status_code, [e.get("code") for e in errors])
        return body.get("result")

    # -- the project ------------------------------------------------------

    def ensure_project(self) -> str:
        """The project's pages.dev address, creating the project the first time."""
        if self._subdomain:
            return self._subdomain
        try:
            project = self._call("GET", self._project())
        except PublishError as e:
            if e.status != 404 and PROJECT_NOT_FOUND not in e.codes:
                raise
            project = self._call(
                "POST",
                f"/accounts/{self.config.account_id}/pages/projects",
                json={"name": self.config.project, "production_branch": PRODUCTION_BRANCH},
            )
        self._subdomain = project["subdomain"]
        return self._subdomain

    def site_url(self) -> str:
        return self.config.base_url or f"https://{self.ensure_project()}"

    # -- a deployment -----------------------------------------------------

    def deploy(self, files: Dict[str, bytes], progress: Callable[[str], None] = lambda _: None) -> dict:
        """Upload what Cloudflare lacks and deploy `files` (path -> bytes) as the whole site."""
        assets = {p: (d, file_hash(d, p)) for p, d in files.items() if p not in NOT_ASSETS}
        by_hash = {h: (p, d) for p, (d, h) in assets.items()}
        jwt = self._call("GET", self._project() + "/upload-token")["jwt"]

        def asset_call(path, **kwargs):
            nonlocal jwt
            try:
                return self._call("POST", path, jwt=jwt, **kwargs)
            except PublishError as e:
                if e.status != 401:
                    raise
                jwt = self._call("GET", self._project() + "/upload-token")["jwt"]  # it expired
                return self._call("POST", path, jwt=jwt, **kwargs)

        progress("Checking what Cloudflare already has")
        missing = asset_call("/pages/assets/check-missing", json={"hashes": list(by_hash)}) or []
        batches, batch, size = [], [], 0
        for h in missing:
            path, data = by_hash[h]
            if batch and size + len(data) > UPLOAD_BATCH_BYTES:
                batches.append(batch)
                batch, size = [], 0
            batch.append(
                {
                    "key": h,
                    "value": base64.b64encode(data).decode(),
                    "metadata": {"contentType": mimetypes.guess_type(path)[0] or "application/octet-stream"},
                    "base64": True,
                }
            )
            size += len(data)
        if batch:
            batches.append(batch)
        for i, payload in enumerate(batches, 1):
            progress(f"Uploading {len(missing)} file{'s' if len(missing) != 1 else ''}" + (f" ({i} of {len(batches)})" if len(batches) > 1 else ""))
            asset_call("/pages/assets/upload", json=payload)
        try:
            asset_call("/pages/assets/upsert-hashes", json={"hashes": list(by_hash)})
        except PublishError as e:  # only slows the next upload
            log.warning("Pages upsert-hashes failed: %s", e)

        progress("Deploying")
        manifest = {"/" + p: h for p, (_, h) in assets.items()}
        form = {"manifest": (None, json.dumps(manifest)), "branch": (None, PRODUCTION_BRANCH)}
        for name in NOT_ASSETS:
            if name in files:
                form[name] = (name, files[name], "text/plain")
        deployment = self._call("POST", self._project() + "/deployments", files=form)
        self._wait_for(deployment["id"])
        return deployment

    def _wait_for(self, deployment_id: str, attempts: int = 60):
        for attempt in range(attempts):
            stage = (self._call("GET", f"{self._project()}/deployments/{deployment_id}") or {}).get("latest_stage") or {}
            if stage.get("name") == "deploy" and stage.get("status") == "success":
                return
            if stage.get("status") == "failure":
                raise PublishError(f"Cloudflare could not finish the deployment (it failed at the {stage.get('name')} stage).")
            self.sleep(2)
        raise PublishError("Cloudflare is taking too long to finish the deployment; check the Pages dashboard.")

    def prune(self, keep: str) -> List[str]:
        """Delete every deployment but `keep`: older ones stay reachable at their own addresses.
        Returns what could not be deleted."""
        failed, page = [], 1
        while True:
            listed = self._call("GET", f"{self._project()}/deployments?per_page=25&page={page}") or []
            for deployment in listed:
                if deployment["id"] == keep:
                    continue
                try:
                    self._call("DELETE", f"{self._project()}/deployments/{deployment['id']}?force=true")
                except PublishError as e:
                    failed.append(f"{deployment.get('url') or deployment['id']}: {e}")
            if len(listed) < 25:
                return failed
            page += 1

    def verify_gone(self, url: str, marker: str, attempts: int = 10) -> None:
        """Fetch a taken-down address: it must no longer serve the page."""
        last = "the page"
        for attempt in range(attempts):
            try:
                response = self.http.get(url, timeout=20, headers={"Cache-Control": "no-cache"})
                if response.status_code != 200 or marker not in response.text:
                    return
            except requests.RequestException:
                return  # nothing is served
            self.sleep(3)
        raise PublishError(f"The page was replaced but {url} still serves it (Cloudflare may be holding a copy). Try again shortly.")

    def verify(self, url: str, marker: str, attempts: int = 30) -> None:
        """Fetch the published page: a deploy that serves 404s still reports success."""
        last = "no answer"
        for attempt in range(attempts):
            try:
                response = self.http.get(url, timeout=20, headers={"Cache-Control": "no-cache"})
                if response.status_code == 200 and marker in response.text:
                    return
                last = f"HTTP {response.status_code}"
            except requests.RequestException as e:
                last = str(e)
            self.sleep(3)
        raise PublishError(f"The deployment finished but the page does not load at {url} ({last}). Try again in a minute.")


#: Replaced in tests.
def make_client() -> CloudflarePages:
    config = PagesConfig.from_env()
    if config is None:
        raise PublishError(SETUP)
    return CloudflarePages(config)


# --------------------------------------------------------------------------- publishing


class Publisher:
    """Keeps the live site and the `publication` table in step. One deploy at a time."""

    def __init__(self, database: Database):
        self.database = database
        self._lock = threading.Lock()

    def publication(self, document_id: int) -> Optional[Publication]:
        """The document's row, live or taken down."""
        with self.database.read() as db:
            return db.scalar(select(Publication).where(Publication.document_id == document_id))

    def live(self, document_id: int) -> Optional[Publication]:
        row = self.publication(document_id)
        return row if row is not None and row.live else None

    def any_for(self, session_id: str) -> bool:
        """Is any page of this session on the internet?"""
        from .store.models import Document

        with self.database.read() as db:
            return db.scalar(
                select(Publication.id)
                .join(Document, Document.id == Publication.document_id)
                .where(Document.session_id == session_id, Publication.live)
                .limit(1)
            ) is not None

    def _rest_of_site(self, document_id: int) -> Dict[str, str]:
        """Every other address, each as it must be served now: live pages as published, taken-down ones as the notice."""
        with self.database.read() as db:
            return {
                p.slug: p.html if p.live else TOMBSTONE
                for p in db.scalars(select(Publication).where(Publication.document_id != document_id))
            }

    def publish(
        self,
        *,
        document_id: int,
        title: str,
        topic: str,
        show_question: bool,
        visual: dict,
        sources: Dict[int, dict],
        progress: Callable[[str], None] = lambda _: None,
    ) -> dict:
        client = make_client()
        with self._lock:
            progress("Looking up the Cloudflare project")
            base = client.site_url().rstrip("/")
            existing = self.publication(document_id)
            slug = existing.slug if existing else secrets.token_hex(10)
            url = f"{base}/r/{slug}/"
            stamp = now()
            update = existing is not None and existing.live
            first = existing.published_at if update else stamp
            page = render_page(
                title=title,
                topic=topic,
                show_question=show_question,
                visual=visual,
                sources=sources,
                published=_day(first),
                updated=_day(stamp) if update else None,
            )
            deployment = client.deploy(build_site({**self._rest_of_site(document_id), slug: page}), progress)
            with self.database.write() as db:
                row = db.scalar(select(Publication).where(Publication.document_id == document_id))
                if row is None:
                    row = Publication(document_id=document_id, slug=slug)
                    db.add(row)
                row.published_at = first
                row.url, row.title, row.show_question, row.html = url, title, show_question, page
                row.visual_created, row.updated_at = visual["created"], stamp
                row.live, row.removed_at = True, None
            warnings = client.prune(deployment["id"])
            progress("Checking that the page loads")
            client.verify(url, marker='id="data"')
            return {"url": url, "warnings": warnings}

    def publish_html(
        self,
        *,
        document_id: int,
        title: str,
        show_question: bool,
        content_stamp: str,
        render: Callable[[str, Optional[str]], str],
        progress: Callable[[str], None] = lambda _: None,
    ) -> dict:
        """Publish any self-contained HTML page (e.g. Product Hunt report) through Cloudflare Pages."""
        client = make_client()
        with self._lock:
            progress("Looking up the Cloudflare project")
            base = client.site_url().rstrip("/")
            existing = self.publication(document_id)
            slug = existing.slug if existing else secrets.token_hex(10)
            url = f"{base}/r/{slug}/"
            stamp = now()
            update = existing is not None and existing.live
            first = existing.published_at if update else stamp
            page = render(_day(first), _day(stamp) if update else None)
            deployment = client.deploy(build_site({**self._rest_of_site(document_id), slug: page}), progress)
            with self.database.write() as db:
                row = db.scalar(select(Publication).where(Publication.document_id == document_id))
                if row is None:
                    row = Publication(document_id=document_id, slug=slug)
                    db.add(row)
                row.published_at = first
                row.url, row.title, row.show_question, row.html = url, title, show_question, page
                row.visual_created, row.updated_at = content_stamp, stamp
                row.live, row.removed_at = True, None
            warnings = client.prune(deployment["id"])
            progress("Checking that the page loads")
            client.verify(url, marker='id="data"')
            return {"url": url, "warnings": warnings}

    def unpublish(self, document_id: int, progress: Callable[[str], None] = lambda _: None) -> dict:
        """Take the page down. Its address is not removed from the site but served a "taken down" notice: Cloudflare keeps
        serving the last copy of a path that merely disappears, and its cache cannot be purged for pages.dev."""
        client = make_client()
        with self._lock:
            row = self.live(document_id)
            if row is None:
                return {"warnings": []}
            deployment = client.deploy(build_site({**self._rest_of_site(document_id), row.slug: TOMBSTONE}), progress)
            with self.database.write() as db:
                stored = db.get(Publication, row.id)
                stored.live, stored.removed_at, stored.html = False, now(), TOMBSTONE
            progress("Deleting the earlier deployments")
            failed = client.prune(deployment["id"])
            progress("Checking that the page is gone")
            client.verify_gone(row.url, marker='id="data"')
            if failed:
                raise PublishError(
                    "The page is taken down, but Cloudflare would not delete older deployments of the site, which stay reachable at "
                    "their own addresses until they are deleted in the Pages dashboard: " + "; ".join(failed)
                )
            return {"warnings": []}


def _day(stamp: str) -> str:
    return datetime.fromisoformat(stamp).astimezone().strftime("%B %-d, %Y")
