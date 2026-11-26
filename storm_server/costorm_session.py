"""A Co-STORM round table: warm start, then one turn at a time, reports on request."""

from typing import Optional

from knowledge_storm.collaborative_storm.engine import CoStormRunner
from knowledge_storm.collaborative_storm.modules.callback import BaseCallbackHandler

from . import logs
from .core import build_costorm_lm_config, build_costorm_runner, costorm_argument, make_retriever
from .session import Invalid, Session
from .store import read
from .store.round_table import load_round_table, save_report, save_round_table


class ProgressEvents(BaseCallbackHandler):
    def __init__(self, session: "CoStormSession"):
        self.session = session

    def on_turn_policy_planning_start(self, **kw):
        self.session.progress("planning", "Choosing who speaks next")

    def on_expert_action_planning_start(self, **kw):
        self.session.progress("planning", "Deciding what to say")

    def on_expert_information_collection_start(self, **kw):
        self.session.progress("searching", "Searching")

    def on_expert_information_collection_end(self, info, **kw):
        self.session.progress("read", f"Read {len(info)} passages")

    def on_expert_utterance_polishing_start(self, **kw):
        self.session.progress("writing", "Writing")

    def on_mindmap_insert_start(self, **kw):
        self.session.progress("mindmap", "Adding to the mind map")

    def on_mindmap_reorg_start(self, **kw):
        self.session.progress("mindmap", "Reorganising the mind map")

    def on_expert_list_update_start(self, **kw):
        self.session.progress("planning", "Updating the panel of experts")

    def on_warmstart_update(self, message, **kw):
        self.session.progress("warmstart", message)


class CoStormSession(Session):
    mode = "costorm"

    def __init__(self, manager, sid):
        super().__init__(manager, sid)
        self.runner: Optional[CoStormRunner] = None
        self._published_sources: set = set()

    def mode_snapshot(self, db, row) -> dict:
        snapshot = read.round_table_snapshot(db, row)
        self._published_sources.update(snapshot["sources"])
        return snapshot

    def report(self) -> Optional[dict]:
        with self.database.read() as db:
            return read.report(db, self.id)

    # -- engine -----------------------------------------------------------

    def _ensure_runner(self) -> CoStormRunner:
        if self.runner is not None:
            return self.runner
        lm_config = build_costorm_lm_config(self.option("strongModel"), self.option("fastModel"), self.recorder)
        k = int(self.option("resultsPerQuery", 6))
        self.rm = make_retriever(self.option("search"), k, on_problem=self.warn)
        argument = costorm_argument(self.topic, k, int(self.option("experts", 3)))
        state = None
        if self.has_turns():
            with self.database.read() as db:
                state = load_round_table(db, self.id)
        self.runner = build_costorm_runner(argument, lm_config, self.rm, ProgressEvents(self), state)
        return self.runner

    def _save(self, phase: str):
        job_id = self.job["id"] if self.job else None
        with self.database.write() as db:
            save_round_table(db, self.id, self.runner.to_dict(), job_id, phase)
        try:
            stage = self.runner.dump_logging_and_reset()
        except Exception:  # noqa: BLE001 - the log is a nicety
            return
        # Prompts and responses are in the database; the timings go to the log.
        for name, entry in (stage or {}).items():
            if isinstance(entry, dict):
                entry = {k: v for k, v in entry.items() if k != "lm_history"}
            logs.append(self.id, "stages", {"stage": name, "job": job_id, **(entry if isinstance(entry, dict) else {})})

    def _publish_since(self, last_turn: int):
        """Everything a turn changed: new turns, new sources, mind map, panel, usage."""
        with self.database.read() as db:
            sources = read.round_table_sources(db, self.id)
            added = {k: v for k, v in sources.items() if k not in self._published_sources}
            self._published_sources.update(added)
            if added:
                self.publish("sources", added)
            known = set(sources)
            for turn in read.conversation_turns(db, self.id, after=last_turn):
                self.publish("turn", read.round_table_turn(turn, known))
            self.publish("mindmap", read.mind_map(db, self.id))
            self.publish("experts", read.experts(db, self.id))
            self.publish("usage", read.usage(db, self.id))

    def _turns_stored(self) -> int:
        with self.database.read() as db:
            return read.turn_count(db, self.id)

    def _next_turn(self):
        before = self._turns_stored()
        self._ensure_runner().step()
        self._save("discussion")
        self._publish_since(before)

    # -- jobs -------------------------------------------------------------

    def _require_warm(self):
        if not self.has_turns():
            raise Invalid("The warm start has not finished yet; resume the session first.")

    def start_warm_start(self) -> dict:
        if self.has_turns():
            raise Invalid("This session has already been warmed up.")

        def work():
            runner = self._ensure_runner()
            self.progress("warmstart", "Researching the topic from several perspectives (a few minutes)")
            runner.warm_start()
            self._save("briefing")
            self._publish_since(0)
            return "idle"

        return self.start("warm_start", work)

    def start_step(self) -> dict:
        self._require_warm()

        def work():
            self._next_turn()
            return "idle"

        return self.start("step", work)

    def start_message(self, text: str) -> dict:
        self._require_warm()
        text = text.strip()
        if not text:
            raise Invalid("The message is empty.")

        def work():
            before = self._turns_stored()
            self._ensure_runner().step(user_utterance=text)
            self._save("discussion")
            self._publish_since(before)
            self._next_turn()
            return "idle"

        return self.start("message", work)

    def start_autoplay(self, turns: int) -> dict:
        self._require_warm()
        if not 1 <= turns <= 20:
            raise Invalid("Autoplay runs between 1 and 20 turns.")

        def work():
            for done in range(turns):
                self.check_stop()
                self.update_job(turnsLeft=turns - done)
                self._next_turn()
            return "idle"

        return self.start("autoplay", work, stoppable=True, turnsLeft=turns)

    def start_report(self) -> dict:
        self._require_warm()

        def work():
            runner = self._ensure_runner()
            self.progress("mindmap", "Reorganising the mind map")
            runner.knowledge_base.reorganize()
            self.progress("report", "Writing the report")
            markdown = runner.generate_report()
            self._save("discussion")
            with self.database.write() as db:
                document = save_report(db, self.id, markdown, len(runner.conversation_history), self.job["id"])
            self._publish_since(self._turns_stored())
            self.publish("report", self.report())
            if self.wants_visual():
                self.make_visual(*self._report_inputs(document.id))
            return "idle"

        return self.start("report", work)

    def _report_inputs(self, document_id: Optional[int] = None):
        with self.database.read() as db:
            written = read.reports(db, self.id)
            document = next((d for d in written if d.id == document_id), None) if document_id else (written[-1] if written else None)
            if document is None:
                raise Invalid("Write a report first.")
            return document.id, document.markdown, read.round_table_sources(db, self.id)

    def _document_inputs(self):
        return self._report_inputs()

    def start_visual(self) -> dict:
        """The visual version of the latest report."""
        inputs = self._report_inputs()

        def work():
            self.make_visual(*inputs)
            return "idle"

        return self.start("visual", work)

    def start_resume(self) -> dict:
        return self.start_warm_start()

    def old_report(self, at_turn: int) -> Optional[str]:
        with self.database.read() as db:
            for document in read.reports(db, self.id):
                if document.at_turn == at_turn:
                    return document.markdown
        return None

