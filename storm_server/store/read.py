"""Rows to the JSON the frontends use (web/shared/types.ts). Everything derived is derived
here: a session's status from its jobs, its topic from its first turn, its token use
from its model calls."""

import re
from typing import Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session as Db
from sqlalchemy.orm import selectinload

from .article import _document, done_stages, join_perspective, research_threads
from .evidence import EVIDENCE_LOADS
from .models import (
    Document,
    Evidence,
    EvidencePassage,
    Job,
    LlmCall,
    MindMapEvidence,
    MindMapNode,
    Model,
    Publication,
    Participant,
    ResearchSession,
    Thread,
    Turn,
    TurnEvidence,
    TurnQuery,
    Visual,
    VisualSection,
)

CITATION = re.compile(r"\[(\d+)\]")
MODE = {"round_table": "costorm", "article": "storm", "product_hunt": "product_hunt"}
KIND = {v: k for k, v in MODE.items()}
SPEAKER = {"user": "guest", "moderator": "moderator", "expert": "expert", "perspective": "expert", "assistant": "expert"}
ARTICLE_STAGES = ("research", "outline", "article", "polish")


def topic_of(db: Db, session_id: str) -> str:
    return (
        db.scalar(
            select(Turn.text)
            .join(Thread)
            .where(Thread.session_id == session_id, Thread.kind == "conversation", Turn.position == 0)
        )
        or ""
    )


def turn_count(db: Db, session_id: str) -> int:
    return db.scalar(
        select(func.count(Turn.id))
        .join(Thread)
        .where(Thread.session_id == session_id, Thread.kind == "conversation", Turn.position > 0)
    )


def last_job(db: Db, session_id: str) -> Optional[Job]:
    return db.scalar(select(Job).where(Job.session_id == session_id).order_by(Job.started_at.desc(), Job.id.desc()).limit(1))



def settled_status(db: Db, row: ResearchSession) -> tuple:
    """(status, error, warning) when no job is running."""
    job = last_job(db, row.id)
    if job is not None:
        if job.ended_at is None:
            # The server stopped mid-job. Multi-turn sessions keep every finished turn, so
            # only one that never got through its first turn needs anything.
            if row.kind in ("round_table", "product_hunt") and turn_count(db, row.id):
                return "idle", None, job.warning
            return "interrupted", job.error, job.warning
        return job.outcome or "idle", job.error, job.warning
    if row.kind == "article":
        return ("done" if "polish" in done_stages(db, row.id) else "interrupted"), None, None
    return ("idle" if turn_count(db, row.id) else "interrupted"), None, None


def usage(db: Db, session_id: str) -> dict:
    rows = db.execute(
        select(Model.name, func.sum(LlmCall.prompt_tokens), func.sum(LlmCall.completion_tokens))
        .join(LlmCall, LlmCall.model_id == Model.id)
        .join(Job, Job.id == LlmCall.job_id)
        .where(Job.session_id == session_id)
        .group_by(Model.name)
    )
    return {name: {"prompt_tokens": p or 0, "completion_tokens": c or 0} for name, p, c in rows}


def summary(db: Db, row: ResearchSession, live: Optional[dict] = None) -> dict:
    """`live`: {status, job} of a job running right now, from the server's memory."""
    status, error, warning = settled_status(db, row)
    job = last_job(db, row.id)
    if live is not None:
        status, error, warning = live["status"], None, live.get("warning")
    updated = max(filter(None, [row.created_at, job and job.started_at, job and job.ended_at]))
    has_report = db.scalar(
        select(Document.id)
        .where(Document.session_id == row.id, Document.kind.in_(("article", "product_report")))
        .limit(1)
    ) is not None
    return {
        "id": row.id,
        "mode": MODE[row.kind],
        "topic": topic_of(db, row.id),
        "created": row.created_at,
        "updated": updated,
        "status": status,
        "error": error,
        "warning": warning,
        "turnCount": turn_count(db, row.id),
        "hasReport": has_report,
        "outputStyle": row.output_style,
        "published": db.scalar(
            select(Publication.id)
            .join(Document, Document.id == Publication.document_id)
            .where(Document.session_id == row.id, Publication.live)
            .limit(1)
        )
        is not None,
        "job": dict(live["job"]) if live and live.get("job") else None,
    }


def _source(number: int, evidence: Evidence) -> dict:
    return {
        "id": number,
        "url": evidence.page.canonical_url,
        "title": evidence.page.title or evidence.page.canonical_url,
        "description": evidence.description or "",
        "snippets": [ep.passage.text for ep in evidence.passages],
    }


def _citations(text: str, known) -> List[int]:
    out = []
    for match in CITATION.findall(text or ""):
        n = int(match)
        if n in known and n not in out:
            out.append(n)
    return out


# --------------------------------------------------------------------------- round table


def round_table_turn(turn: Turn, known) -> dict:
    return {
        "index": turn.position - 1,
        "role": turn.participant.name,
        "roleDescription": turn.participant.description or "",
        "kind": turn.kind,
        "speaker": SPEAKER[turn.participant.kind],
        "phase": turn.phase or "discussion",
        "markdown": turn.text,
        "citations": _citations(turn.text, known),
        "queries": [tq.query.text for tq in turn.queries],
        "retrieved": len(turn.evidence),
    }


def round_table_sources(db: Db, session_id: str) -> Dict[int, dict]:
    cited = db.scalars(
        select(Evidence).where(Evidence.session_id == session_id, Evidence.citation.is_not(None)).options(*EVIDENCE_LOADS)
    )
    return {e.citation: _source(e.citation, e) for e in cited}


def conversation_turns(db: Db, session_id: str, after: int = 0) -> List[Turn]:
    return list(
        db.scalars(
            select(Turn)
            .join(Thread)
            .where(Thread.session_id == session_id, Thread.kind == "conversation", Turn.position > after)
            .order_by(Turn.position)
            .options(selectinload(Turn.participant), selectinload(Turn.queries).selectinload(TurnQuery.query), selectinload(Turn.evidence))
        )
    )


def mind_map(db: Db, session_id: str) -> Optional[dict]:
    nodes = list(db.scalars(select(MindMapNode).where(MindMapNode.session_id == session_id)))
    if not nodes:
        return None
    by_node: Dict[int, List[int]] = {}
    for node_id, citation in db.execute(
        select(MindMapEvidence.node_id, Evidence.citation)
        .join(Evidence, Evidence.id == MindMapEvidence.evidence_id)
        .join(MindMapNode, MindMapNode.id == MindMapEvidence.node_id)
        .where(MindMapNode.session_id == session_id)
    ):
        if citation is not None:
            by_node.setdefault(node_id, []).append(citation)
    children: Dict[Optional[int], List[MindMapNode]] = {}
    for node in nodes:
        children.setdefault(node.parent_id, []).append(node)

    def build(node: MindMapNode) -> dict:
        return {
            "name": node.name,
            "sources": sorted(by_node.get(node.id, [])),
            "children": [build(c) for c in sorted(children.get(node.id, []), key=lambda n: n.position)],
        }

    roots = children.get(None, [])
    return build(roots[0]) if roots else None


def experts(db: Db, session_id: str) -> List[dict]:
    rows = db.scalars(
        select(Participant)
        .where(Participant.session_id == session_id, Participant.kind == "expert", Participant.panel_position.is_not(None))
        .order_by(Participant.panel_position)
    )
    return [{"name": p.name, "description": p.description or ""} for p in rows]


def visual(db: Db, document_id: int) -> Optional[dict]:
    """A document's visual version, in the shape of web/shared/types.ts `Visual`."""
    found = db.scalar(
        select(Visual)
        .where(Visual.document_id == document_id)
        .options(selectinload(Visual.sections).selectinload(VisualSection.blocks), selectinload(Visual.model))
    )
    if found is None:
        return None
    return {
        "id": found.id,
        "created": found.created_at,
        "title": found.title,
        "model": found.model.spec,
        "sections": [
            {
                "title": section.title,
                "gist": section.gist,
                "blocks": [
                    {
                        "id": block.id,
                        "subsection": block.subsection,
                        "format": block.format,
                        "why": block.why,
                        "data": block.data,
                        "original": block.original,
                    }
                    for block in section.blocks
                ],
            }
            for section in found.sections
        ],
    }


def publication(db: Db, document_id: int) -> Optional[dict]:
    """Where a document's visual version is published, if it is."""
    row = db.scalar(select(Publication).where(Publication.document_id == document_id, Publication.live))
    if row is None:
        return None
    drawn = db.scalar(select(Visual.created_at).where(Visual.document_id == document_id))
    return {
        "url": row.url,
        "title": row.title,
        "showQuestion": row.show_question,
        "published": row.published_at,
        "updated": row.updated_at,
        # The visual version has been drawn again since the page was published.
        "outdated": drawn is not None and drawn != row.visual_created,
    }


def article_document(db: Db, session_id: str) -> Optional[Document]:
    return _document(db, session_id, "article", "final")


def reports(db: Db, session_id: str) -> List[Document]:
    return list(
        db.scalars(
            select(Document)
            .where(Document.session_id == session_id, Document.kind == "article", Document.stage == "final")
            .order_by(Document.id)
        )
    )


def report(db: Db, session_id: str) -> Optional[dict]:
    written = reports(db, session_id)
    if not written:
        return None
    latest = written[-1]
    return {
        "markdown": latest.markdown,
        "atTurn": latest.at_turn,
        "created": latest.created_at,
        "history": [{"atTurn": d.at_turn, "created": d.created_at} for d in written],
        "visual": visual(db, latest.id),
        "publication": publication(db, latest.id),
    }


def round_table_snapshot(db: Db, row: ResearchSession) -> dict:
    sources = round_table_sources(db, row.id)
    known = set(sources)
    return {
        "experts": experts(db, row.id),
        "turns": [round_table_turn(t, known) for t in conversation_turns(db, row.id)],
        "mindMap": mind_map(db, row.id),
        "sources": sources,
        "report": report(db, row.id),
    }


# --------------------------------------------------------------------------- article


def article_phase(db: Db, session_id: str) -> str:
    done = done_stages(db, session_id)
    if "polish" in done:
        return "done"
    if "research" not in done:
        return "perspectives"
    return next(s for s in ARTICLE_STAGES if s not in done)


def research(db: Db, session_id: str) -> List[dict]:
    out = []
    for thread in research_threads(db, session_id):
        turns = thread.turns
        out.append(
            {
                "perspective": join_perspective(thread.participant.name, thread.participant.description),
                "dialogue": [
                    {"question": q.text, "answer": a.text, "queries": [tq.query.text for tq in a.queries]}
                    for q, a in zip(turns[0::2], turns[1::2])
                ],
            }
        )
    return out


def article(db: Db, session_id: str) -> Optional[dict]:
    document = _document(db, session_id, "article", "final") or _document(db, session_id, "article", "draft")
    if document is None:
        return None
    pages = {c.page_id for c in document.citations}
    passages: Dict[int, List[str]] = {}
    descriptions: Dict[int, str] = {}
    for evidence in db.scalars(
        select(Evidence)
        .where(Evidence.session_id == session_id, Evidence.page_id.in_(pages))
        .options(selectinload(Evidence.passages).selectinload(EvidencePassage.passage))
    ):
        texts = passages.setdefault(evidence.page_id, [])
        for ep in evidence.passages:
            if ep.passage.text not in texts:
                texts.append(ep.passage.text)
        if evidence.description and evidence.page_id not in descriptions:
            descriptions[evidence.page_id] = evidence.description
    sources = {
        c.number: {
            "id": c.number,
            "url": c.page.canonical_url,
            "title": c.page.title or c.page.canonical_url,
            "description": descriptions.get(c.page_id, ""),
            "snippets": passages.get(c.page_id, []),
        }
        for c in document.citations
    }
    return {
        "markdown": document.markdown,
        "sources": sources,
        "polished": document.stage == "final",
        "visual": visual(db, document.id) if document.stage == "final" else None,
        "publication": publication(db, document.id) if document.stage == "final" else None,
    }


def article_snapshot(db: Db, row: ResearchSession) -> dict:
    found = research(db, row.id)
    outline = _document(db, row.id, "outline", "final")
    draft = _document(db, row.id, "outline", "draft")
    return {
        "phase": article_phase(db, row.id),
        "perspectives": [r["perspective"] for r in found],
        "research": found,
        "outline": outline.markdown if outline else None,
        "draftOutline": draft.markdown if draft else None,
        "article": article(db, row.id),
    }

