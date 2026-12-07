"""HTTP API (REST + server-sent events) and the built web UI, on 127.0.0.1."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import signal
import threading
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import providers, publish, search
from .core import Settings
from .events import sse_encode
from .manager import NotFound, SessionManager
from .session import Busy, Invalid

STATIC = Path(__file__).resolve().parent / "static"
UI_NOT_BUILT = """<!doctype html><title>STORM</title>
<body style="font: 16px system-ui; max-width: 40rem; margin: 4rem auto">
<h1>The web UI is not built yet</h1>
<p>The server is running, but there is no UI to show. Build it once:</p>
<pre>cd web &amp;&amp; pnpm install &amp;&amp; pnpm build</pre>
<p>then restart the server (<code>./storm serve</code>). The terminal client (<code>./storm chat</code>) works without it.</p>
"""


class NewSession(BaseModel):
    mode: str = "costorm"
    topic: str
    options: dict = Field(default_factory=dict)


class Publish(BaseModel):
    title: Optional[str] = None
    showQuestion: bool = False


class Message(BaseModel):
    text: str


class Autoplay(BaseModel):
    turns: int = 3


class ProductPatch(BaseModel):
    status: Optional[str] = None
    userNotes: Optional[str] = None


class SourceRequest(BaseModel):
    productIds: Optional[list[int]] = None
    refresh: bool = False
    geoAnchor: Optional[str] = None
    radiusMiles: Optional[float] = None


class EnrichRequest(BaseModel):
    productIds: Optional[list[int]] = None
    targetCoverage: float = 0.80


def session_calls(session) -> list:
    """The session's model calls, newest first: what was asked and what came back."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from .store.models import Job, LlmCall

    with session.database.read() as db:
        calls = db.scalars(
            select(LlmCall)
            .join(Job)
            .where(Job.session_id == session.id)
            .order_by(LlmCall.id.desc())
            .options(selectinload(LlmCall.model), selectinload(LlmCall.messages), selectinload(LlmCall.outputs))
        )
        return [
            {
                "id": c.id,
                "job": c.job_id,
                "model": c.model.spec,
                "purpose": c.purpose,
                "startedAt": c.started_at,
                "durationMs": c.duration_ms,
                "promptTokens": c.prompt_tokens,
                "completionTokens": c.completion_tokens,
                "cached": c.cached,
                "error": c.error,
                "messages": [{"role": m.role, "content": m.content} for m in c.messages],
                "outputs": [o.text for o in c.outputs],
            }
            for c in calls
        ]


def create_app(settings: Optional[Settings] = None, manager_factory=None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        mgr = (manager_factory or SessionManager)(settings, loop)
        app.state.manager = mgr

        # Uvicorn waits for open HTTP connections (including SSE streams) to end
        # before running lifespan shutdown. Closing event streams as soon as a
        # shutdown signal arrives lets Ctrl+C and dev reloads exit cleanly
        # instead of hitting timeout_graceful_shutdown with CancelledError logs.
        previous = {}
        installed = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                prev = signal.getsignal(sig)
                if callable(prev):

                    def _on_signal(signum, frame, _prev=prev):
                        mgr.close()
                        _prev(signum, frame)

                    signal.signal(sig, _on_signal)
                    previous[sig] = prev
                    installed[sig] = _on_signal
        try:
            yield
        finally:
            mgr.close()
            for sig, prev in previous.items():
                if signal.getsignal(sig) is installed[sig]:
                    signal.signal(sig, prev)

    app = FastAPI(title="STORM", lifespan=lifespan)

    def manager(request: Request) -> SessionManager:
        return request.app.state.manager

    @app.exception_handler(NotFound)
    async def not_found(_, exc):
        return JSONResponse({"detail": f"No session {exc}"}, status_code=404)

    @app.exception_handler(Busy)
    async def busy(_, exc: Busy):
        return JSONResponse({"detail": str(exc), "job": exc.job}, status_code=409)

    @app.exception_handler(Invalid)
    async def invalid(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    def session_of(request: Request, sid: str, mode: Optional[str] = None, modes: Optional[tuple] = None):
        session = manager(request).get(sid)
        allowed = modes or ((mode,) if mode else None)
        if allowed and session.mode not in allowed:
            labels = {"costorm": "round-table", "storm": "article", "product_hunt": "product-hunt"}
            names = " or ".join(labels.get(m, m) for m in allowed)
            raise Invalid(f"Only {names} sessions do that.")
        return session

    # -- service ----------------------------------------------------------

    @app.get("/api/health")
    async def health():
        listed, searches = await asyncio.gather(
            asyncio.to_thread(providers.describe_all, False), asyncio.to_thread(search.describe_search)
        )
        return {
            "providers": [{k: p[k] for k in ("id", "label", "available", "setup")} for p in listed],
            "search": searches,
            "defaultSearch": search.default_search(),
        }

    @app.get("/api/search-providers")
    async def search_providers():
        return await asyncio.to_thread(search.describe_search)

    @app.get("/api/providers")
    async def list_providers(refresh: bool = False):
        if refresh:
            for p in providers.PROVIDERS:
                p._cache = None
        return await asyncio.to_thread(providers.describe_all, True)

    @app.get("/api/config")
    async def config():
        strong, fast = await asyncio.gather(
            asyncio.to_thread(providers.full_spec, settings.strong_model, settings.auth),
            asyncio.to_thread(providers.full_spec, settings.fast_model, settings.auth),
        )
        return {
            "strongModel": strong,
            "fastModel": fast,
            "search": search.default_search(),
            "costorm": {"experts": 3, "resultsPerQuery": 6},
            "storm": {"perspectives": 3, "questions": 3, "resultsPerQuery": 3},
            "product_hunt": {"resultsPerQuery": 5, "domainMode": "auto", "startStage": "auto"},
        }

    # -- sessions ---------------------------------------------------------

    @app.get("/api/sessions")
    async def list_sessions(request: Request):
        return await asyncio.to_thread(manager(request).list)

    @app.post("/api/sessions", status_code=201)
    async def create_session(request: Request, body: NewSession):
        return manager(request).create(body.mode, body.topic, body.options).summary()

    @app.get("/api/sessions/{sid}/llm-calls")
    async def llm_calls(request: Request, sid: str):
        session = session_of(request, sid)
        return await asyncio.to_thread(session_calls, session)

    @app.get("/api/sessions/{sid}")
    async def get_session(request: Request, sid: str):
        session = session_of(request, sid)
        return await asyncio.to_thread(session.snapshot)

    @app.delete("/api/sessions/{sid}", status_code=204)
    async def delete_session(request: Request, sid: str):
        manager(request).delete(sid)

    @app.post("/api/sessions/{sid}/step", status_code=202)
    async def step(request: Request, sid: str):
        return session_of(request, sid, "costorm").start_step()

    @app.post("/api/sessions/{sid}/messages", status_code=202)
    async def message(request: Request, sid: str, body: Message):
        return session_of(request, sid, modes=("costorm", "product_hunt")).start_message(body.text)

    @app.patch("/api/sessions/{sid}/products/{pid}")
    async def patch_product(request: Request, sid: str, pid: int, body: ProductPatch):
        from .product_hunt.store_ops import _UNSET

        session = session_of(request, sid, "product_hunt")
        kwargs = {}
        if "status" in body.model_fields_set:
            kwargs["status"] = body.status
        if "userNotes" in body.model_fields_set:
            kwargs["user_notes"] = body.userNotes
        if not kwargs:
            raise Invalid("Nothing to update; provide status and/or userNotes.")
        return await asyncio.to_thread(
            session.update_product,
            pid,
            status=kwargs.get("status", _UNSET),
            user_notes=kwargs.get("user_notes", _UNSET),
        )

    @app.post("/api/sessions/{sid}/source", status_code=202)
    async def source_shortlist(request: Request, sid: str, body: Optional[SourceRequest] = None):
        req = body or SourceRequest()
        return session_of(request, sid, "product_hunt").start_source(
            product_ids=req.productIds,
            refresh=req.refresh,
            geo_anchor=req.geoAnchor,
            radius_miles=req.radiusMiles,
        )

    @app.post("/api/sessions/{sid}/enrich", status_code=202)
    async def enrich_specs(request: Request, sid: str, body: Optional[EnrichRequest] = None):
        req = body or EnrichRequest()
        return session_of(request, sid, "product_hunt").start_enrich(
            product_ids=req.productIds,
            target_coverage=req.targetCoverage,
        )

    @app.post("/api/sessions/{sid}/autoplay", status_code=202)
    async def autoplay(request: Request, sid: str, body: Autoplay):
        return session_of(request, sid, "costorm").start_autoplay(body.turns)

    @app.post("/api/sessions/{sid}/report", status_code=202)
    async def report(request: Request, sid: str):
        return session_of(request, sid, "costorm").start_report()

    @app.post("/api/sessions/{sid}/visual", status_code=202)
    async def visual(request: Request, sid: str):
        return session_of(request, sid).start_visual()

    @app.get("/api/publishing")
    async def publishing():
        return publish.status()

    @app.get("/api/sessions/{sid}/publish-preview", response_class=HTMLResponse)
    async def publish_preview(request: Request, sid: str, title: Optional[str] = None, showQuestion: bool = False):
        html = await asyncio.to_thread(session_of(request, sid).publish_preview, title, showQuestion)
        return HTMLResponse(html)

    @app.post("/api/sessions/{sid}/publish", status_code=202)
    async def publish_session(request: Request, sid: str, body: Publish):
        return session_of(request, sid).start_publishing(body.title, body.showQuestion)

    @app.delete("/api/sessions/{sid}/publish", status_code=202)
    async def unpublish_session(request: Request, sid: str):
        return session_of(request, sid).start_unpublishing()

    @app.post("/api/sessions/{sid}/resume", status_code=202)
    async def resume(request: Request, sid: str):
        return session_of(request, sid).start_resume()

    @app.post("/api/sessions/{sid}/stop", status_code=202)
    async def stop(request: Request, sid: str):
        return {"stopping": session_of(request, sid).stop()}

    @app.get("/api/sessions/{sid}/report.md", response_class=PlainTextResponse)
    async def report_markdown(request: Request, sid: str):
        session = session_of(request, sid)
        if session.mode == "storm":
            text = await asyncio.to_thread(session.article_markdown)
        elif session.mode == "product_hunt":
            text = await asyncio.to_thread(session.report_markdown)
        else:
            text = ((await asyncio.to_thread(session.report)) or {}).get("markdown")
        if text is None:
            raise HTTPException(404, "No report yet")
        name = session.id + (".md" if session.mode == "storm" else "-report.md")
        return PlainTextResponse(
            text, media_type="text/markdown", headers={"Content-Disposition": f'attachment; filename="{name}"'}
        )

    @app.get("/api/sessions/{sid}/export.ods")
    async def export_ods(request: Request, sid: str):
        session = session_of(request, sid, "product_hunt")
        data = await asyncio.to_thread(session.export_ods)
        return Response(
            content=data,
            media_type="application/vnd.oasis.opendocument.spreadsheet",
            headers={"Content-Disposition": f'attachment; filename="{session.id}.ods"'},
        )

    @app.get("/api/sessions/{sid}/export.html", response_class=HTMLResponse)
    async def export_html(
        request: Request,
        sid: str,
        title: Optional[str] = None,
        showQuestion: bool = True,
        download: bool = False,
    ):
        session = session_of(request, sid, "product_hunt")
        html = await asyncio.to_thread(session.export_html, title, showQuestion)
        headers = {"Content-Disposition": f'attachment; filename="{session.id}.html"'} if download else {}
        return HTMLResponse(html, headers=headers)

    @app.get("/api/sessions/{sid}/reports/{at_turn}")
    async def old_report(request: Request, sid: str, at_turn: int):
        session = session_of(request, sid, "costorm")
        markdown = await asyncio.to_thread(session.old_report, at_turn)
        if markdown is None:
            raise HTTPException(404, "No report at that turn")
        return {"markdown": markdown, "atTurn": at_turn}

    # -- live updates -----------------------------------------------------

    def event_stream(bus, after: Optional[int], last_event_id: Optional[str]):
        if last_event_id and last_event_id.isdigit():
            after = int(last_event_id)

        async def body():
            if bus.closed:
                return
            # Sent at once so the browser sees the stream open even when nothing happens.
            yield "retry: 2000\n: connected\n\n"
            async for event in bus.stream(after):
                yield sse_encode(event)

        return StreamingResponse(
            body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    @app.get("/api/events")
    async def all_events(request: Request, after: Optional[int] = None, last_event_id: Optional[str] = Header(None)):
        return event_stream(manager(request).bus, after, last_event_id)

    @app.get("/api/sessions/{sid}/events")
    async def session_events(
        request: Request, sid: str, after: Optional[int] = None, last_event_id: Optional[str] = Header(None)
    ):
        return event_stream(session_of(request, sid).bus, after, last_event_id)

    # -- the web UI -------------------------------------------------------

    if STATIC.exists():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            if path == "api" or path.startswith("api/"):
                raise HTTPException(404)
            candidate = STATIC / path
            if path and candidate.is_file() and STATIC in candidate.resolve().parents:
                return FileResponse(candidate)
            return FileResponse(STATIC / "index.html")

    else:

        @app.get("/", include_in_schema=False)
        async def ui_not_built():
            return HTMLResponse(UI_NOT_BUILT, status_code=503)

    return app
