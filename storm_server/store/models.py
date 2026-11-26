"""The database: every session, what it found and said, and every model call.

Both kinds of session are stored the same way. A session is a conversation that starts
with the user's turn (the topic); a round table continues it turn by turn, an article
has that one user turn. Research happens in extra threads, and reports and articles are
documents written from the session. Nothing that can be computed is stored: a session's
status comes from its jobs, its token use from its model calls, its topic from its first
turn.

Pages and passages are shared by all sessions; a URL is stored once, by its canonical
form (see canonical.py), and so is each distinct passage of a page.
"""

import time
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, Integer, MetaData, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def sortable_id() -> str:
    """Ids that sort by creation time: milliseconds, then randomness."""
    return f"{time.time_ns() // 1_000_000:012x}{uuid.uuid4().hex[:8]}"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


CASCADE = "all, delete-orphan"


# --------------------------------------------------------------------------- reference data


class Model(Base):
    """A language model as one provider serves it."""

    __tablename__ = "model"
    __table_args__ = (UniqueConstraint("provider", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))

    @property
    def spec(self) -> str:
        return f"{self.provider}/{self.name}"


# --------------------------------------------------------------------------- the web


class Page(Base):
    __tablename__ = "page"

    id: Mapped[int] = mapped_column(primary_key=True)
    canonical_url: Mapped[str] = mapped_column(Text, unique=True)
    #: The URL as first found, for links.
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[Optional[str]] = mapped_column(Text)

    passages: Mapped[List["Passage"]] = relationship(back_populates="page")


class Passage(Base):
    __tablename__ = "passage"
    __table_args__ = (UniqueConstraint("page_id", "text_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    page_id: Mapped[int] = mapped_column(ForeignKey("page.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
    #: sha256 of the normalized text (canonical.text_hash).
    text_hash: Mapped[str] = mapped_column(String(64))

    page: Mapped[Page] = relationship(back_populates="passages")


# --------------------------------------------------------------------------- sessions


class ResearchSession(Base):
    __tablename__ = "session"
    __table_args__ = (
        CheckConstraint("kind IN ('round_table', 'article')", name="kind"),
        CheckConstraint("output_style IN ('article', 'visual')", name="output_style"),
    )

    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    #: What the finished document is turned into: article (the cited text only) or visual (also made into visuals).
    output_style: Mapped[str] = mapped_column(String(20), default="article", server_default="article")
    strong_model_id: Mapped[int] = mapped_column(ForeignKey("model.id"))
    fast_model_id: Mapped[int] = mapped_column(ForeignKey("model.id"))
    search: Mapped[str] = mapped_column(String(40))
    results_per_query: Mapped[int] = mapped_column(Integer)
    experts: Mapped[Optional[int]] = mapped_column(Integer)
    perspectives: Mapped[Optional[int]] = mapped_column(Integer)
    questions: Mapped[Optional[int]] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(String(32), default=now)

    strong_model: Mapped[Model] = relationship(foreign_keys=[strong_model_id])
    fast_model: Mapped[Model] = relationship(foreign_keys=[fast_model_id])
    jobs: Mapped[List["Job"]] = relationship(back_populates="session", cascade=CASCADE, order_by="Job.started_at")
    participants: Mapped[List["Participant"]] = relationship(back_populates="session", cascade=CASCADE)
    threads: Mapped[List["Thread"]] = relationship(back_populates="session", cascade=CASCADE, order_by="Thread.position")
    questions_asked: Mapped[List["Question"]] = relationship(cascade=CASCADE)
    queries: Mapped[List["Query"]] = relationship(cascade=CASCADE)
    evidence: Mapped[List["Evidence"]] = relationship(back_populates="session", cascade=CASCADE)
    mind_map_nodes: Mapped[List["MindMapNode"]] = relationship(cascade=CASCADE)
    documents: Mapped[List["Document"]] = relationship(back_populates="session", cascade=CASCADE, order_by="Document.id")


class Job(Base):
    """One thing a session was asked to do: a warm start, a turn, a report, a STORM run…"""

    __tablename__ = "job"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"), index=True)
    op: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[str] = mapped_column(String(32), default=now)
    #: Unset while running; unset with no live worker means the server stopped mid-job.
    ended_at: Mapped[Optional[str]] = mapped_column(String(32))
    outcome: Mapped[Optional[str]] = mapped_column(String(32))
    error: Mapped[Optional[str]] = mapped_column(Text)
    warning: Mapped[Optional[str]] = mapped_column(Text)

    session: Mapped["ResearchSession"] = relationship(back_populates="jobs")
    llm_calls: Mapped[List["LlmCall"]] = relationship(cascade=CASCADE)


class LlmCall(Base):
    __tablename__ = "llm_call"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("job.id", ondelete="CASCADE"), index=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("model.id"))
    #: The engine's slot for the model: question_answering_lm, outline_gen_lm, …
    purpose: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[str] = mapped_column(String(32))
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer)
    prompt_tokens: Mapped[Optional[int]] = mapped_column(Integer)
    completion_tokens: Mapped[Optional[int]] = mapped_column(Integer)
    #: Answered from the response cache, so not billed.
    cached: Mapped[bool] = mapped_column(default=False)
    error: Mapped[Optional[str]] = mapped_column(Text)

    model: Mapped[Model] = relationship()
    messages: Mapped[List["LlmMessage"]] = relationship(cascade=CASCADE, order_by="LlmMessage.position")
    outputs: Mapped[List["LlmOutput"]] = relationship(cascade=CASCADE, order_by="LlmOutput.position")


class LlmMessage(Base):
    __tablename__ = "llm_message"

    call_id: Mapped[int] = mapped_column(ForeignKey("llm_call.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)


class LlmOutput(Base):
    __tablename__ = "llm_output"

    call_id: Mapped[int] = mapped_column(ForeignKey("llm_call.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(Text)


# --------------------------------------------------------------------------- who speaks, what was said


class Participant(Base):
    __tablename__ = "participant"
    __table_args__ = (
        UniqueConstraint("session_id", "kind", "name"),
        CheckConstraint("kind IN ('user', 'moderator', 'expert', 'perspective')", name="kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))
    #: As the engine names it ("Guest" for the user, a role for an expert).
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[Optional[str]] = mapped_column(Text)
    #: Round table: seat on the current panel of experts; unset when not on it.
    panel_position: Mapped[Optional[int]] = mapped_column(Integer)

    session: Mapped["ResearchSession"] = relationship(back_populates="participants")


class Thread(Base):
    __tablename__ = "thread"
    __table_args__ = (
        UniqueConstraint("session_id", "kind", "position"),
        CheckConstraint("kind IN ('conversation', 'research', 'warmstart_original')", name="kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24))
    position: Mapped[int] = mapped_column(Integer)
    #: Research: the perspective the questions come from.
    participant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("participant.id"))

    session: Mapped["ResearchSession"] = relationship(back_populates="threads")
    participant: Mapped[Optional[Participant]] = relationship()
    turns: Mapped[List["Turn"]] = relationship(back_populates="thread", cascade=CASCADE, order_by="Turn.position")


class Turn(Base):
    __tablename__ = "turn"
    __table_args__ = (UniqueConstraint("thread_id", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("thread.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    participant_id: Mapped[int] = mapped_column(ForeignKey("participant.id"))
    job_id: Mapped[Optional[str]] = mapped_column(ForeignKey("job.id", ondelete="SET NULL"))
    #: topic | Original Question | Information Request | Potential Answer | Further Details | …
    kind: Mapped[str] = mapped_column(String(40))
    #: Round table: briefing (from the warm start) or discussion.
    phase: Mapped[Optional[str]] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(Text)
    raw_text: Mapped[Optional[str]] = mapped_column(Text)
    claim: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(32), default=now)

    thread: Mapped[Thread] = relationship(back_populates="turns")
    participant: Mapped[Participant] = relationship()
    queries: Mapped[List["TurnQuery"]] = relationship(cascade=CASCADE, order_by="TurnQuery.position")
    evidence: Mapped[List["TurnEvidence"]] = relationship(cascade=CASCADE, order_by="TurnEvidence.position")


# --------------------------------------------------------------------------- searching and finding


class Question(Base):
    __tablename__ = "question"
    __table_args__ = (UniqueConstraint("session_id", "text"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)


class Query(Base):
    __tablename__ = "query"
    __table_args__ = (UniqueConstraint("session_id", "text"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)


class TurnQuery(Base):
    __tablename__ = "turn_query"

    turn_id: Mapped[int] = mapped_column(ForeignKey("turn.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    query_id: Mapped[int] = mapped_column(ForeignKey("query.id", ondelete="CASCADE"))

    query: Mapped[Query] = relationship()


class Evidence(Base):
    """Passages of one page, found by one session for one question and query."""

    __tablename__ = "evidence"
    __table_args__ = (
        UniqueConstraint("session_id", "identity"),
        UniqueConstraint("session_id", "citation"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"))
    page_id: Mapped[int] = mapped_column(ForeignKey("page.id"), index=True)
    question_id: Mapped[Optional[int]] = mapped_column(ForeignKey("question.id", ondelete="CASCADE"))
    query_id: Mapped[Optional[int]] = mapped_column(ForeignKey("query.id", ondelete="CASCADE"))
    #: The search result's description of the page for this query.
    description: Mapped[Optional[str]] = mapped_column(Text)
    #: Round table: the [n] it is cited by.
    citation: Mapped[Optional[int]] = mapped_column(Integer)
    #: sha256 over page, passages, question and query: the same finding is stored once.
    identity: Mapped[str] = mapped_column(String(64))

    session: Mapped["ResearchSession"] = relationship(back_populates="evidence")
    page: Mapped[Page] = relationship()
    question: Mapped[Optional[Question]] = relationship()
    query: Mapped[Optional[Query]] = relationship()
    passages: Mapped[List["EvidencePassage"]] = relationship(cascade=CASCADE, order_by="EvidencePassage.position")


class EvidencePassage(Base):
    __tablename__ = "evidence_passage"

    evidence_id: Mapped[int] = mapped_column(ForeignKey("evidence.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    passage_id: Mapped[int] = mapped_column(ForeignKey("passage.id"), index=True)

    passage: Mapped[Passage] = relationship()


class TurnEvidence(Base):
    """What a turn read before it was written."""

    __tablename__ = "turn_evidence"

    turn_id: Mapped[int] = mapped_column(ForeignKey("turn.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    evidence_id: Mapped[int] = mapped_column(ForeignKey("evidence.id", ondelete="CASCADE"))

    evidence: Mapped[Evidence] = relationship()


# --------------------------------------------------------------------------- the round table's mind map


class MindMapNode(Base):
    __tablename__ = "mind_map_node"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("mind_map_node.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(Text)
    summary: Mapped[Optional[str]] = mapped_column(Text)
    summary_stale: Mapped[bool] = mapped_column(default=True)

    evidence: Mapped[List["MindMapEvidence"]] = relationship(cascade=CASCADE)


class MindMapEvidence(Base):
    __tablename__ = "mind_map_evidence"

    node_id: Mapped[int] = mapped_column(ForeignKey("mind_map_node.id", ondelete="CASCADE"), primary_key=True)
    evidence_id: Mapped[int] = mapped_column(ForeignKey("evidence.id", ondelete="CASCADE"), primary_key=True)


# --------------------------------------------------------------------------- what was written


class Document(Base):
    __tablename__ = "document"
    __table_args__ = (
        CheckConstraint("kind IN ('outline', 'article')", name="kind"),
        CheckConstraint("stage IN ('draft', 'final')", name="stage"),
        Index("ix_document_session_kind", "session_id", "kind", "stage"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"))
    job_id: Mapped[Optional[str]] = mapped_column(ForeignKey("job.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(20))
    stage: Mapped[str] = mapped_column(String(20))
    #: Round table: how many turns of the conversation it covers.
    at_turn: Mapped[Optional[int]] = mapped_column(Integer)
    markdown: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(32), default=now)

    session: Mapped["ResearchSession"] = relationship(back_populates="documents")
    citations: Mapped[List["DocumentCitation"]] = relationship(cascade=CASCADE, order_by="DocumentCitation.number")
    visual: Mapped[Optional["Visual"]] = relationship(back_populates="document", cascade=CASCADE, uselist=False)
    publication: Mapped[Optional["Publication"]] = relationship(back_populates="document", cascade=CASCADE, uselist=False)


class DocumentCitation(Base):
    """What a [n] in a document points at: a page, and the evidence when known."""

    __tablename__ = "document_citation"

    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    page_id: Mapped[int] = mapped_column(ForeignKey("page.id"))
    evidence_id: Mapped[Optional[int]] = mapped_column(ForeignKey("evidence.id", ondelete="CASCADE"))

    page: Mapped[Page] = relationship()
    evidence: Mapped[Optional[Evidence]] = relationship()


# --------------------------------------------------------------------------- the visual version of a document

VISUAL_FORMATS = ("lead", "flowchart", "tree", "concept_map", "comparison", "evidence", "bullets", "hub", "callout", "text")


class Visual(Base):
    """A document (an article, or a round table's report) re-expressed as blocks, one per subsection.

    Its citations are the document's own: a block's [n] numbers mean what they mean there.
    """

    __tablename__ = "visual"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), unique=True)
    job_id: Mapped[Optional[str]] = mapped_column(ForeignKey("job.id", ondelete="SET NULL"))
    model_id: Mapped[int] = mapped_column(ForeignKey("model.id"))
    created_at: Mapped[str] = mapped_column(String(32), default=now)
    #: The model's short title for the document; unset for a visual made before it asked for one.
    title: Mapped[Optional[str]] = mapped_column(Text)

    document: Mapped[Document] = relationship(back_populates="visual")
    model: Mapped[Model] = relationship()
    sections: Mapped[List["VisualSection"]] = relationship(
        back_populates="visual", cascade=CASCADE, order_by="VisualSection.position"
    )


class VisualSection(Base):
    __tablename__ = "visual_section"
    __table_args__ = (UniqueConstraint("visual_id", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    visual_id: Mapped[int] = mapped_column(ForeignKey("visual.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    gist: Mapped[str] = mapped_column(Text, default="")

    visual: Mapped[Visual] = relationship(back_populates="sections")
    blocks: Mapped[List["VisualBlock"]] = relationship(cascade=CASCADE, order_by="VisualBlock.position")


class VisualBlock(Base):
    __tablename__ = "visual_block"
    __table_args__ = (
        UniqueConstraint("section_id", "position"),
        CheckConstraint("format IN ('" + "', '".join(VISUAL_FORMATS) + "')", name="format"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    section_id: Mapped[int] = mapped_column(ForeignKey("visual_section.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    #: The subsection's title; "Introduction" for the text before a section's first subsection.
    subsection: Mapped[str] = mapped_column(Text)
    format: Mapped[str] = mapped_column(String(20))
    #: The model's one sentence on why this format fits.
    why: Mapped[str] = mapped_column(Text, default="")
    #: The format's own shape (web/shared/types.ts), validated before it is stored.
    data: Mapped[dict] = mapped_column(JSON)
    #: The subsection as written, so the visual can be checked against it.
    original: Mapped[str] = mapped_column(Text, default="")


# --------------------------------------------------------------------------- sharing


class Publication(Base):
    """A document's visual version published as a page on Cloudflare Pages.

    The page is kept here as it was published: every deployment replaces the whole site, so
    each deploy is made from all of these.
    """

    __tablename__ = "publication"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), unique=True)
    #: The unguessable path component: the page is at /r/<slug>/.
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    show_question: Mapped[bool] = mapped_column(default=False)
    html: Mapped[str] = mapped_column(Text)
    #: When the visual version that was published was made, to tell if it has been redrawn since.
    visual_created: Mapped[str] = mapped_column(String(32))
    published_at: Mapped[str] = mapped_column(String(32), default=now)
    updated_at: Mapped[str] = mapped_column(String(32), default=now)
    #: False once taken down. The row stays: the address must keep serving a "taken down" page, because a path that
    #: simply disappears from a deployment keeps being served from Cloudflare's edge, as it last was.
    live: Mapped[bool] = mapped_column(default=True, server_default="1")
    removed_at: Mapped[Optional[str]] = mapped_column(String(32))

    document: Mapped[Document] = relationship(back_populates="publication")
