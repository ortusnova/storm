"""Owns every session: finds them in the database, creates them, and limits parallel jobs if asked."""

import asyncio
import contextlib
import logging
import os
from datetime import datetime
from typing import Optional

from sqlalchemy import delete, select

from . import providers, search
from .publish import Publisher
from .core import Settings, slugify
from .costorm_session import CoStormSession
from .events import EventBus
from .product_hunt.session import ProductHuntSession
from .session import Busy, Invalid, Session, session_ids
from .storm_session import StormSession
from .store import read
from .store.db import Database, model_row, remove_unused_pages
from .store.legacy import import_legacy_sessions
from .store.models import ResearchSession
from .store.round_table import add_topic_turn

log = logging.getLogger("storm")

MODES = {"costorm": CoStormSession, "storm": StormSession, "product_hunt": ProductHuntSession}


class NotFound(Exception):
    pass


class SessionManager:
    def __init__(
        self,
        settings: Settings,
        loop: asyncio.AbstractEventLoop,
        max_parallel: Optional[int] = None,
        database: Optional[Database] = None,
    ):
        self.settings = settings
        self.loop = loop
        self.database = database or Database(settings.db_path)
        self.sessions: dict[str, Session] = {}
        self.publisher = Publisher(self.database)
        self.bus = EventBus(loop)
        self._closing = False
        if max_parallel is None:
            env = os.getenv("STORM_MAX_PARALLEL_SESSIONS")
            max_parallel = int(env) if env else None
        self.max_parallel = max_parallel
        self._semaphore = asyncio.Semaphore(max_parallel) if max_parallel else None
        self._running = 0
        if settings.legacy_sessions_dir and settings.legacy_sessions_dir.is_dir():
            imported = import_legacy_sessions(self.database, settings.legacy_sessions_dir)
            if imported:
                log.warning("Imported %d session folders into %s", imported, self.database.path)

    def close(self) -> None:
        """Close all open event streams and ask active jobs to stop. Safe from any thread or signal handler."""
        if self._closing:
            return
        self._closing = True
        self.bus.close()
        if not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self._close_sessions)
            except RuntimeError:
                pass

    def _close_sessions(self) -> None:
        for session in list(self.sessions.values()):
            session.bus.close()
            if session.job is not None:
                session.stop_requested.set()

    # -- parallel limit ---------------------------------------------------

    def would_queue(self) -> bool:
        return self.max_parallel is not None and self._running >= self.max_parallel

    @contextlib.asynccontextmanager
    async def slot(self):
        if self._semaphore is None:
            self._running += 1
            try:
                yield
            finally:
                self._running -= 1
            return
        async with self._semaphore:
            self._running += 1
            try:
                yield
            finally:
                self._running -= 1

    # -- the session list -------------------------------------------------

    def announce(self, summary: dict):
        self.bus.publish("session", summary)

    def announce_progress(self, session: Session, text: str):
        self.bus.publish("progress", {"id": session.id, "text": text})

    def list(self) -> list:
        with self.database.read() as db:
            out = []
            for row in db.scalars(select(ResearchSession)):
                live = self.sessions.get(row.id)
                out.append(read.summary(db, row, live._live() if live else None))
        return sorted(out, key=lambda s: s.get("updated") or s.get("created") or "", reverse=True)

    def get(self, sid: str) -> Session:
        if sid in self.sessions:
            return self.sessions[sid]
        with self.database.read() as db:
            row = db.get(ResearchSession, sid)
            if row is None:
                raise NotFound(sid)
            mode = read.MODE[row.kind]
        session = MODES[mode](self, sid)
        self.sessions[sid] = session
        return session

    # -- creating and deleting --------------------------------------------

    def create(self, mode: str, topic: str, options: Optional[dict] = None) -> Session:
        if mode not in MODES:
            raise Invalid(f"Unknown mode {mode!r}; use 'costorm', 'storm', or 'product_hunt'.")
        topic = topic.strip()
        if not topic:
            raise Invalid("The topic is empty.")
        options = {k: v for k, v in (options or {}).items() if v not in (None, "")}
        output_style = options.get("outputStyle") or "article"
        if output_style not in ("article", "visual"):
            raise Invalid(f"Unknown output style {output_style!r}; use 'article' or 'visual'.")
        domain_mode = options.get("domainMode") or "auto"
        if mode == "product_hunt" and domain_mode not in ("auto", "local_physical", "ecommerce", "hybrid"):
            raise Invalid(f"Unknown domainMode {domain_mode!r}; use 'auto', 'local_physical', 'ecommerce', or 'hybrid'.")
        models = {}
        for key, default in (("strongModel", self.settings.strong_model), ("fastModel", self.settings.fast_model)):
            try:
                chosen, model = providers.resolve(options.get(key) or default, options.get("auth") or self.settings.auth)
            except providers.CredentialError as e:
                raise Invalid(str(e)) from None
            models[key] = f"{chosen.id}/{model}"
        try:
            search_id = search.search_provider(options.get("search")).id
        except search.SearchUnavailable as e:
            raise Invalid(str(e)) from None

        with self.database.write() as db:
            base = f"{datetime.now():%Y%m%d-%H%M}-{slugify(topic)}"
            sid, n = base, 2
            existing = set(session_ids(db))
            while sid in existing:
                sid, n = f"{base}-{n}", n + 1
            row = ResearchSession(
                id=sid,
                kind=read.KIND[mode],
                strong_model_id=model_row(db, models["strongModel"]).id,
                fast_model_id=model_row(db, models["fastModel"]).id,
                search=search_id,
                output_style=output_style,
                domain_mode=domain_mode if mode == "product_hunt" else None,
                results_per_query=int(options.get("resultsPerQuery") or (6 if mode == "costorm" else (5 if mode == "product_hunt" else 3))),
                experts=int(options.get("experts") or 3) if mode == "costorm" else None,
                perspectives=int(options.get("perspectives") or 3) if mode == "storm" else None,
                questions=int(options.get("questions") or 3) if mode == "storm" else None,
            )
            db.add(row)
            db.flush()
            add_topic_turn(db, sid, topic)

        session = MODES[mode](self, sid)
        self.sessions[sid] = session
        if mode == "costorm":
            session.start_warm_start()
        else:
            session.start_run()
        return session

    def delete(self, sid: str):
        session = self.get(sid)
        if session.job is not None:
            raise Busy(session.job)
        if self.publisher.any_for(sid):
            raise Invalid("This session is published. Unpublish it first, or its page stays on the internet.")
        with self.database.write() as db:
            # Every row a session owns cascades from it in the schema.
            db.execute(delete(ResearchSession).where(ResearchSession.id == sid))
            remove_unused_pages(db)
        self.sessions.pop(sid, None)
        self.bus.publish("deleted", {"id": sid})
