"""A Product Hunt session: multi-turn dual-domain product research with .ods & HTML/Cloudflare exports."""

from typing import Optional

from .. import providers, publish as sharing, search
from ..search import SearchProblem
from ..session import Invalid, Session
from ..store import read
from .export_html import render_product_html, suggest_title
from .export_ods import render_ods
from .pipeline import run_followup_turn, run_initial_hunt
from .store_ops import hunt_snapshot, latest_report_document


class _HuntSearchAdapter:
    """Exposes a `problem` attribute matching `WebSearchRM` so `Session._run` records warnings."""

    def __init__(self):
        self.problem = SearchProblem()


class ProductHuntSession(Session):
    mode = "product_hunt"
    settled = "idle"

    def __init__(self, manager, sid: str):
        super().__init__(manager, sid)
        self.rm = _HuntSearchAdapter()

    def mode_snapshot(self, db, row) -> dict:
        return hunt_snapshot(db, row)

    def _build_lms(self):
        strong_prov, strong_model = providers.resolve(self.option("strongModel"))
        fast_prov, fast_model = providers.resolve(self.option("fastModel"))
        strong_lm = self.recorder.attach(
            strong_prov.make_lm(strong_model, 6000), "ph_strong_lm", f"{strong_prov.id}/{strong_model}"
        )
        fast_lm = self.recorder.attach(
            fast_prov.make_lm(fast_model, 3000), "ph_fast_lm", f"{fast_prov.id}/{fast_model}"
        )
        return strong_lm, fast_lm

    def _publish_state(self, previous_turns: int):
        snap = self.snapshot()
        if snap.get("sources"):
            self.publish("sources", snap["sources"])
        for turn in snap.get("turns") or []:
            if turn["index"] >= previous_turns:
                self.publish("turn", turn)
        self.publish(
            "hunt.data",
            {
                "spec": snap.get("spec"),
                "products": snap.get("products") or [],
                "vendors": snap.get("vendors") or [],
                "listings": snap.get("listings") or [],
                "report": snap.get("report"),
            },
        )
        self.publish_usage()

    def _run_initial(self) -> str:
        strong_lm, fast_lm = self._build_lms()
        provider = search.search_provider(self.option("search"))
        before = 0
        run_initial_hunt(
            database=self.database,
            session_id=self.id,
            topic=self.topic,
            domain_mode_override=self.option("domainMode", "auto"),
            strong_lm=strong_lm,
            fast_lm=fast_lm,
            provider=provider,
            results_per_query=int(self.option("resultsPerQuery", 5)),
            job_id=self.job["id"] if self.job else None,
            problem=self.rm.problem,
            progress=self.progress,
            warn=self.warn,
            check_stop=self.check_stop,
        )
        self._publish_state(before)
        return "idle"

    def _run_followup(self, text: str) -> str:
        strong_lm, fast_lm = self._build_lms()
        provider = search.search_provider(self.option("search"))
        with self.database.read() as db:
            before = read.turn_count(db, self.id)
        run_followup_turn(
            database=self.database,
            session_id=self.id,
            user_message=text,
            strong_lm=strong_lm,
            fast_lm=fast_lm,
            provider=provider,
            results_per_query=int(self.option("resultsPerQuery", 5)),
            job_id=self.job["id"] if self.job else None,
            problem=self.rm.problem,
            progress=self.progress,
            warn=self.warn,
            check_stop=self.check_stop,
        )
        self._publish_state(before)
        return "idle"

    # -- jobs -------------------------------------------------------------

    def start_run(self) -> dict:
        if self.has_turns():
            raise Invalid("The initial Product Hunt research is already done; send a follow-up message instead.")
        return self.start("hunt", self._run_initial, stoppable=True)

    def start_resume(self) -> dict:
        return self.start_run()

    def start_message(self, text: str) -> dict:
        text = text.strip()
        if not text:
            raise Invalid("The message is empty.")
        if not self.has_turns():
            raise Invalid("Wait for the initial hunt to finish (or resume it) before sending follow-up messages.")
        return self.start("followup", lambda: self._run_followup(text), stoppable=True)

    def outcome_when_stopped(self) -> str:
        return "idle" if self.has_turns() else "interrupted"

    # -- reports & exports ------------------------------------------------

    def _latest_document(self):
        with self.database.read() as db:
            doc = latest_report_document(db, self.id)
        if doc is None:
            raise Invalid("No Product Hunt report yet.")
        return doc

    def report_markdown(self) -> Optional[str]:
        with self.database.read() as db:
            doc = latest_report_document(db, self.id)
            return doc.markdown if doc else None

    def export_ods(self) -> bytes:
        snap = self.snapshot()
        if not snap.get("report") and not snap.get("products") and not snap.get("listings"):
            raise Invalid("No Product Hunt results to export yet.")
        return render_ods(snap)

    def export_html(self, title: Optional[str] = None, show_question: bool = True) -> str:
        snap = self.snapshot()
        if not snap.get("report") and not snap.get("products") and not snap.get("listings"):
            raise Invalid("No Product Hunt results to preview yet.")
        return render_product_html(
            snap,
            title=title,
            show_question=show_question,
            model_spec=self.option("strongModel", ""),
        )

    # -- Cloudflare Pages publishing (visual preview + optional publish) --

    def publish_preview(self, title: Optional[str], show_question: bool) -> str:
        self._latest_document()
        return self.export_html(title=title, show_question=show_question)

    def start_publishing(self, title: Optional[str], show_question: bool) -> dict:
        doc = self._latest_document()
        if not sharing.status()["configured"]:
            raise Invalid(sharing.SETUP)

        def work():
            snap = self.snapshot()
            chosen = (title or "").strip() or suggest_title(self.topic, snap.get("spec"))
            result = self.manager.publisher.publish_html(
                document_id=doc.id,
                title=chosen,
                show_question=show_question,
                content_stamp=doc.created_at,
                render=lambda pub_day, upd_day: render_product_html(
                    snap,
                    title=chosen,
                    show_question=show_question,
                    model_spec=self.option("strongModel", ""),
                    published=pub_day,
                    updated=upd_day,
                ),
                progress=lambda text: self.progress("publish", text),
            )
            self._announce_publication(doc.id)
            if result["warnings"]:
                self.warn("Published, but old deployments could not be deleted: " + "; ".join(result["warnings"]))
            return self.settled

        return self.start("publish", work)

    def start_unpublishing(self) -> dict:
        doc = self._latest_document()
        if self.manager.publisher.live(doc.id) is None:
            raise Invalid("This is not published.")
        if not sharing.status()["configured"]:
            raise Invalid(sharing.SETUP)

        def work():
            self.manager.publisher.unpublish(doc.id, progress=lambda text: self.progress("publish", text))
            self._announce_publication(doc.id)
            return self.settled

        return self.start("unpublish", work)
