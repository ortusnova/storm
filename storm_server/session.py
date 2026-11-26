"""What every session has: its row in the database, an event bus, and at most one job.

The database holds everything about a session. What lives only in memory is what a
running job is doing right now (its progress and live status), the event bus, and the
engine objects, which are rebuilt from the database when needed.
"""

import asyncio
import logging
import threading
from typing import Callable, Optional

from sqlalchemy import select

from . import providers, visual
from .anthropic_lm import AnthropicSubscriptionError
from .anthropic_oauth import OAuthError
from .core import CredentialError
from .events import EventBus
from .search import SearchProblem, SearchUnavailable
from .store import read
from .store.llm import LlmRecorder
from .store.visual import save_visual
from .store.models import Job, ResearchSession, now, sortable_id

log = logging.getLogger("storm")


class Busy(Exception):
    def __init__(self, job: dict):
        super().__init__(f"session is busy: {job['op']}")
        self.job = job


class Invalid(Exception):
    """The command does not apply to this session in its current state."""


class Stopped(Exception):
    """Raised inside a job when a stop was requested between turns or stages."""


class Session:
    mode: str = ""

    def __init__(self, manager, sid: str):
        self.manager = manager
        self.database = manager.database
        self.id = sid
        self.bus = EventBus(manager.loop)
        #: The running job, as the frontends see it; None when idle.
        self.job: Optional[dict] = None
        self.live_status: Optional[str] = None
        self.live_warning: Optional[str] = None
        self.stop_requested = threading.Event()
        #: The session's retriever, once built; it records search problems per job.
        self.rm = None
        self.recorder = LlmRecorder(self.database, lambda: self.job["id"] if self.job else None)
        with self.database.read() as db:
            row = db.get(ResearchSession, sid)
            self.settings = {
                "strongModel": row.strong_model.spec,
                "fastModel": row.fast_model.spec,
                "search": row.search,
                "resultsPerQuery": row.results_per_query,
                "experts": row.experts,
                "perspectives": row.perspectives,
                "questions": row.questions,
                "outputStyle": row.output_style,
            }
            self.topic = read.topic_of(db, sid)

    def option(self, name: str, default=None):
        value = self.settings.get(name)
        return default if value is None else value

    # -- state ------------------------------------------------------------

    def _live(self) -> Optional[dict]:
        if self.job is None:
            return None
        return {"status": self.live_status or "running", "job": self.job, "warning": self.live_warning}

    def summary(self) -> dict:
        with self.database.read() as db:
            return read.summary(db, db.get(ResearchSession, self.id), self._live())

    def snapshot(self) -> dict:
        with self.database.read() as db:
            row = db.get(ResearchSession, self.id)
            base = read.summary(db, row, self._live())
            base.update(seq=self.bus.seq, usage=read.usage(db, self.id))
            base.update(self.mode_snapshot(db, row))
            return base

    def mode_snapshot(self, db, row) -> dict:
        raise NotImplementedError

    def has_turns(self) -> bool:
        with self.database.read() as db:
            return read.turn_count(db, self.id) > 0

    # -- the visual version -----------------------------------------------

    def wants_visual(self) -> bool:
        return self.option("outputStyle", "article") == "visual"

    def make_visual(self, document_id: int, markdown: str, sources: dict):
        """Inside a job: the visual version of one document, stored and published."""
        provider, model = providers.resolve(self.option("strongModel"))
        spec = f"{provider.id}/{model}"
        lm = self.recorder.attach(provider.make_lm(model, 6000), "visual_lm", spec)
        self.progress("visual", "Drawing the visual version")
        sections = visual.make_visual(
            lm,
            self.topic,
            markdown,
            sources,
            progress=lambda done, total: self.progress("visual", f"Drew {done} of {total} sections"),
            check_stop=self.check_stop,
        )
        if not sections:
            raise Invalid("There is nothing to draw: the document is empty.")
        with self.database.write() as db:
            save_visual(db, document_id, sections, spec, self.job["id"] if self.job else None)
        with self.database.read() as db:
            self.publish("visual", read.visual(db, document_id))

    def start_visual(self) -> dict:
        """Make (or redo) the visual version of the finished document."""
        raise NotImplementedError

    # -- events -----------------------------------------------------------

    def publish(self, type: str, data):
        self.bus.publish(type, data)

    def publish_status(self):
        summary = self.summary()
        self.publish("status", {k: summary[k] for k in ("status", "error", "warning", "job")})
        self.manager.announce(summary)

    def set_live_status(self, status: str):
        self.live_status = status
        self.publish_status()

    def update_job(self, **changes):
        """Change what the running job reports (phase, progress, turns left)."""
        if self.job is None:
            return
        self.job.update(changes)
        self.publish("status", {"status": self.live_status, "error": None, "warning": self.live_warning, "job": dict(self.job)})

    def progress(self, step: str, text: str):
        if self.job is not None:
            self.job["progress"] = text
        self.publish("progress", {"step": step, "text": text})
        self.manager.announce_progress(self, text)

    def warn(self, text: str):
        """A problem that does not stop the job, such as searches finding nothing."""
        if text == self.live_warning:
            return
        self.live_warning = text
        self.publish("warning", {"text": text})
        self.manager.announce_progress(self, text)

    def publish_usage(self):
        with self.database.read() as db:
            self.publish("usage", read.usage(db, self.id))

    def check_stop(self):
        if self.stop_requested.is_set():
            raise Stopped()

    # -- jobs -------------------------------------------------------------

    def start(self, op: str, work: Callable[[], str], stoppable: bool = False, **info) -> dict:
        """Run `work` on a worker thread. It returns the outcome the session ends in."""
        if self.job is not None:
            raise Busy(self.job)
        job_id = sortable_id()
        with self.database.write() as db:
            db.add(Job(id=job_id, session_id=self.id, op=op, started_at=now()))
        self.job = {"id": job_id, "op": op, "stoppable": stoppable, **info}
        self.stop_requested.clear()
        self.live_warning = None
        if self.rm is not None:
            self.rm.problem = SearchProblem()
        job = dict(self.job)
        self.set_live_status("queued" if self.manager.would_queue() else "running")
        asyncio.get_running_loop().create_task(self._run(work))
        return job

    async def _run(self, work):
        job_id, op = self.job["id"], self.job["op"]
        outcome, error = "error", None
        try:
            async with self.manager.slot():
                if self.live_status != "running":
                    self.set_live_status("running")
                outcome = await asyncio.to_thread(self._guarded, work)
        except AnthropicSubscriptionError as e:
            outcome, error = "limited", f"Claude plan limit reached: {e}"
        except (OAuthError, CredentialError) as e:
            outcome, error = "auth_error", str(e)
        except SearchUnavailable as e:
            outcome, error = "error", str(e)
        except Exception as e:  # noqa: BLE001 - reported to the user, the session stays usable
            log.exception("Job %s on %s failed", job_id, self.id)
            outcome, error = "error", f"{type(e).__name__}: {e}"
        finally:
            warning = self.rm.problem.summary() if self.rm is not None else self.live_warning
            try:
                await asyncio.to_thread(self._finish_job, job_id, outcome, error, warning)
            finally:
                self.job = None
                self.live_status = None
                self.live_warning = None
                self.publish_status()
                self.publish_usage()
                self.publish("job_end", {"id": job_id, "op": op, "status": outcome, "error": error})

    def _finish_job(self, job_id, outcome, error, warning):
        with self.database.write() as db:
            job = db.get(Job, job_id)
            job.ended_at, job.outcome, job.error, job.warning = now(), outcome, error, warning

    def _guarded(self, work) -> str:
        try:
            return work()
        except Stopped:
            return self.outcome_when_stopped()

    def outcome_when_stopped(self) -> str:
        return "idle"

    def stop(self) -> bool:
        if self.job is None or not self.job.get("stoppable"):
            return False
        self.stop_requested.set()
        self.set_live_status("stopping")
        return True


def session_ids(db) -> list:
    return list(db.scalars(select(ResearchSession.id).order_by(ResearchSession.created_at.desc())))
