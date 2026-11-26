"""A one-shot STORM article: perspectives → research → outline → article → polish.

The stages are run one by one rather than through `STORMWikiRunner.run()`, so that each
boundary can be reported, a stop can take effect between stages, and a run that was cut
short picks up from the stages already stored. Upstream STORM exchanges stage results
only as files, so each run works in a scratch folder: finished stages are written there
from the database first, and every stage's output is imported right after it.
"""

import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Optional

from knowledge_storm.storm_wiki.engine import STORMWikiRunner, STORMWikiRunnerArguments
from knowledge_storm.storm_wiki.modules.callback import BaseCallbackHandler
from knowledge_storm.utils import truncate_filename
from sqlalchemy import func, select

from . import logs
from .core import build_storm_lm_config, make_retriever
from .session import Invalid, Session
from .store import read
from .store.article import (
    FILES,
    done_stages,
    export_stages,
    forget_research,
    import_article,
    import_outline,
    import_polished,
    import_research,
)
from .store.models import Thread, Turn, TurnEvidence

STAGES = ("perspectives", "research", "outline", "article", "polish")


class StageEvents(BaseCallbackHandler):
    def __init__(self, session: "StormSession"):
        self.session = session

    def on_identify_perspective_start(self, **kw):
        self.session.progress("perspectives", "Finding perspectives on the topic")

    def on_identify_perspective_end(self, perspectives, **kw):
        self.session.perspectives = list(perspectives)
        self.session.publish("storm.perspectives", self.session.perspectives)
        self.session.enter_phase("research")

    def on_information_gathering_start(self, **kw):
        self.session.progress("research", "Interviewing experts, one conversation per perspective")

    def on_dialogue_turn_end(self, dlg_turn, **kw):
        log = dlg_turn.log()
        turn = {"question": log.get("user_utterance", ""), "answer": log.get("agent_utterance", ""), "queries": list(log.get("search_queries") or [])}
        self.session.live_dialogue.append(turn)
        self.session.publish("storm.dialogue", {**turn, "index": len(self.session.live_dialogue) - 1})
        self.session.progress("research", f"{len(self.session.live_dialogue)} questions answered")

    def on_information_organization_start(self, **kw):
        self.session.progress("outline", "Drafting an outline")

    def on_direct_outline_generation_end(self, outline, **kw):
        self.session.publish("storm.outline", {"draft": True, "text": outline})
        self.session.progress("outline", "Refining the outline with the research")

    def on_outline_refinement_end(self, outline, **kw):
        self.session.publish("storm.outline", {"draft": False, "text": outline})


class StormSession(Session):
    mode = "storm"
    settled = "done"

    def __init__(self, manager, sid):
        super().__init__(manager, sid)
        self.perspectives: list = []
        self.live_dialogue: list = []

    def mode_snapshot(self, db, row) -> dict:
        snapshot = read.article_snapshot(db, row)
        if self.job is not None:
            snapshot["phase"] = self.job.get("phase") or snapshot["phase"]
            if not snapshot["research"]:
                snapshot["perspectives"] = list(self.perspectives)
        snapshot["liveDialogue"] = [] if snapshot["research"] else list(self.live_dialogue)
        return snapshot

    def outcome_when_stopped(self) -> str:
        return "interrupted"

    def enter_phase(self, phase: str):
        self.update_job(phase=phase)
        self.publish("storm.phase", phase)

    def article_markdown(self) -> Optional[str]:
        with self.database.read() as db:
            article = read.article(db, self.id)
        return article["markdown"] if article else None

    def _done(self) -> set:
        with self.database.read() as db:
            return done_stages(db, self.id)

    # -- the run ----------------------------------------------------------

    def _build_runner(self, scratch: Path) -> STORMWikiRunner:
        lm_config = build_storm_lm_config(self.option("strongModel"), self.option("fastModel"), self.recorder)
        k = int(self.option("resultsPerQuery", 3))
        args = STORMWikiRunnerArguments(
            output_dir=str(scratch),
            max_conv_turn=int(self.option("questions", 3)),
            max_perspective=int(self.option("perspectives", 3)),
            search_top_k=k,
            max_thread_num=4,
        )
        self.rm = make_retriever(self.option("search"), k, on_problem=self.warn)
        runner = STORMWikiRunner(args, lm_config, self.rm)
        # What run() would set up before its first stage.
        runner.topic = self.topic
        runner.article_dir_name = truncate_filename(self.topic.replace(" ", "_").replace("/", "_"))
        runner.article_output_dir = os.path.join(args.output_dir, runner.article_dir_name)
        os.makedirs(runner.article_output_dir, exist_ok=True)
        return runner

    def _store(self, importer, out: Path):
        with self.database.write() as db:
            importer(db, self.id, out, self.job["id"] if self.job else None)

    def _found_sources(self) -> int:
        with self.database.read() as db:
            return db.scalar(
                select(func.count(TurnEvidence.evidence_id))
                .join(Turn, Turn.id == TurnEvidence.turn_id)
                .join(Thread, Thread.id == Turn.thread_id)
                .where(Thread.session_id == self.id, Thread.kind == "research")
            )

    def _timed(self, stage: str, call):
        clock = time.monotonic()
        result = call()
        logs.append(self.id, "stages", {"stage": stage, "job": self.job["id"] if self.job else None, "seconds": round(time.monotonic() - clock, 1)})
        return result

    def _run_stages(self) -> str:
        scratch = Path(tempfile.mkdtemp(prefix=f"storm-{self.id[:40]}-"))
        try:
            return self._run_in(scratch)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _run_in(self, scratch: Path) -> str:
        runner = self._build_runner(scratch)
        callback = StageEvents(self)
        out = Path(runner.article_output_dir)
        done = self._done()
        topic = self.topic
        with self.database.read() as db:
            export_stages(db, self.id, out)

        if "research" in done:
            table = runner._load_information_table_from_local_fs(str(out / FILES["conversation_log"]))
        else:
            # Research is redone: drop what an earlier attempt left and everything
            # written from it.
            with self.database.write() as db:
                forget_research(db, self.id)
            done = set()
            self.publish("storm.research", [])
            self.enter_phase("perspectives")
            self.perspectives, self.live_dialogue = [], []
            table = self._timed("research", lambda: runner.run_knowledge_curation_module(callback_handler=callback))
            self._store(import_research, out)
            if not self._found_sources():
                problem = (self.rm.problem.summary() if self.rm else None) or "Every search came back empty."
                raise RuntimeError(
                    f"The research found no sources, so there is nothing to write from. {problem} "
                    "Check the search provider, then resume to research again."
                )
        with self.database.read() as db:
            self.publish("storm.research", read.research(db, self.id))
        self.publish_usage()
        self.check_stop()

        if "outline" in done:
            outline = runner._load_outline_from_local_fs(topic, str(out / FILES["outline"]))
        else:
            self.enter_phase("outline")
            outline = self._timed(
                "outline", lambda: runner.run_outline_generation_module(information_table=table, callback_handler=callback)
            )
            self._store(import_outline, out)
            self.publish("storm.outline", {"draft": False, "text": (out / FILES["outline"]).read_text()})
        self.publish_usage()
        self.check_stop()

        if "article" in done:
            draft_article = runner._load_draft_article_from_local_fs(topic, str(out / FILES["article"]), str(out / FILES["references"]))
        else:
            self.enter_phase("article")
            self.progress("article", "Writing the article, one section at a time")
            draft_article = self._timed(
                "article",
                lambda: runner.run_article_generation_module(outline=outline, information_table=table, callback_handler=callback),
            )
            self._store(import_article, out)
            self._publish_article()
        self.publish_usage()
        self.check_stop()

        if "polish" not in done:
            self.enter_phase("polish")
            self.progress("polish", "Writing the lead section and polishing")
            polished = self._timed(
                "polish", lambda: runner.run_article_polishing_module(draft_article=draft_article, remove_duplicate=False)
            )
            # Polishing renumbers the citations, but STORM writes the new index nowhere.
            index = {url: int(n) for url, n in polished.reference["url_to_unified_index"].items()}
            (out / FILES["polished_references"]).write_text(json.dumps({"url_to_unified_index": index}))
            self._store(import_polished, out)
            self._publish_article()

        if self.wants_visual():
            self.check_stop()
            self.enter_phase("visual")
            self._make_visual()

        self.enter_phase("done")
        return "done"

    def _article_inputs(self):
        with self.database.read() as db:
            document = read.article_document(db, self.id)
            if document is None:
                raise Invalid("The article is not finished yet.")
            return document.id, document.markdown, read.article(db, self.id)["sources"]

    def _document_inputs(self):
        return self._article_inputs()

    def _make_visual(self):
        self.make_visual(*self._article_inputs())

    def _has_visual(self) -> bool:
        with self.database.read() as db:
            document = read.article_document(db, self.id)
            return document is not None and read.visual(db, document.id) is not None

    def _publish_article(self):
        with self.database.read() as db:
            self.publish("storm.article", read.article(db, self.id))

    def start_visual(self) -> dict:
        self._article_inputs()

        def work():
            self._make_visual()
            return "done"

        return self.start("visual", work, phase="visual")

    def start_run(self) -> dict:
        if "polish" in self._done():
            if self.wants_visual() and not self._has_visual():
                return self.start_visual()
            raise Invalid("This article is already finished.")
        with self.database.read() as db:
            phase = read.article_phase(db, self.id)
        return self.start("run", self._run_stages, stoppable=True, phase=phase)

    def start_resume(self) -> dict:
        return self.start_run()
