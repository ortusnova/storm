"""Co-STORM's state to rows after every turn, and back to the dict Co-STORM loads from.

Co-STORM appends to its conversation and never rewrites earlier turns, so saving adds
the new turns. The panel of experts and the mind map change freely: the panel is
re-seated and the mind map replaced. Evidence in the knowledge base gets its citation
number, the [n] the conversation and the reports use.
"""

import re
from typing import Dict, List, Optional

from knowledge_storm.interface import Information
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session as Db
from sqlalchemy.orm import selectinload

from .db import participant_row, query_row
from .evidence import EVIDENCE_LOADS, EvidenceCache, evidence_query, info_dict
from .models import (
    Document,
    DocumentCitation,
    Evidence,
    MindMapEvidence,
    MindMapNode,
    Participant,
    Thread,
    Turn,
    TurnEvidence,
    TurnQuery,
)

USER_NAME = "Guest"  # what Co-STORM calls the user
CITATION = re.compile(r"\[(\d+)\]")


def speaker_kind(role: str) -> str:
    if role == USER_NAME:
        return "user"
    if "moderator" in role.lower():
        return "moderator"
    return "expert"


def thread_row(db: Db, session_id: str, kind: str, position: int = 0, participant_id: Optional[int] = None) -> Thread:
    row = db.scalar(
        select(Thread).where(Thread.session_id == session_id, Thread.kind == kind, Thread.position == position)
    )
    if row is None:
        row = Thread(session_id=session_id, kind=kind, position=position, participant_id=participant_id)
        db.add(row)
        db.flush()
    return row


def add_topic_turn(db: Db, session_id: str, topic: str):
    """Every session starts with the user's turn: the topic."""
    user = participant_row(db, session_id, "user", USER_NAME)
    conversation = thread_row(db, session_id, "conversation")
    db.add(Turn(thread_id=conversation.id, position=0, participant_id=user.id, kind="topic", text=topic))
    db.flush()


def add_turn(db: Db, cache: EvidenceCache, thread: Thread, position: int, turn: dict, job_id, phase) -> Turn:
    role = turn.get("role") or ""
    speaker = participant_row(db, cache.session_id, speaker_kind(role), role, (turn.get("role_description") or "").strip())
    row = Turn(
        thread_id=thread.id,
        position=position,
        participant_id=speaker.id,
        job_id=job_id,
        kind=turn.get("utterance_type") or "",
        phase=phase,
        text=turn.get("utterance") or turn.get("raw_utterance") or "",
        raw_text=turn.get("raw_utterance"),
        claim=turn.get("claim_to_make") or None,
    )
    db.add(row)
    db.flush()
    seen = []
    for text in turn.get("queries") or []:
        query = query_row(db, cache.session_id, text)
        if query is not None and query.id not in seen:
            seen.append(query.id)
            db.add(TurnQuery(turn_id=row.id, position=len(seen) - 1, query_id=query.id))
    read = []
    for info in turn.get("raw_retrieved_info") or []:
        evidence = cache.get(info)
        if evidence is not None and evidence.id not in read:
            read.append(evidence.id)
            db.add(TurnEvidence(turn_id=row.id, position=len(read) - 1, evidence_id=evidence.id))
    return row


def save_round_table(db: Db, session_id: str, state: dict, job_id: Optional[str], phase: str):
    """Store what changed in Co-STORM's state. `phase` is for turns added now."""
    cache = EvidenceCache(db, session_id)

    # Knowledge base first: turns cite its numbers.
    infos = (state.get("knowledge_base") or {}).get("info_uuid_to_info_dict") or {}
    by_citation: Dict[int, Evidence] = {}
    for key, info in infos.items():
        evidence = cache.get(info)
        if evidence is not None:
            by_citation[int(key)] = evidence
    db.execute(
        update(Evidence)
        .where(Evidence.session_id == session_id, Evidence.citation.is_not(None))
        .where(Evidence.id.not_in([e.id for e in by_citation.values()] or [-1]))
        .values(citation=None)
    )
    db.flush()
    for number, evidence in by_citation.items():
        if evidence.citation != number:
            db.execute(
                update(Evidence)
                .where(Evidence.session_id == session_id, Evidence.citation == number, Evidence.id != evidence.id)
                .values(citation=None)
            )
            evidence.citation = number
            db.flush()

    conversation = thread_row(db, session_id, "conversation")
    stored = {t.position: t for t in db.scalars(select(Turn).where(Turn.thread_id == conversation.id))}
    for index, turn in enumerate(state.get("conversation_history") or []):
        position = index + 1  # after the topic
        existing = stored.get(position)
        if existing is None:
            add_turn(db, cache, conversation, position, turn, job_id, phase)
        elif existing.text != (turn.get("utterance") or existing.text):
            existing.text = turn["utterance"]
            existing.raw_text = turn.get("raw_utterance")

    archive = state.get("warmstart_conv_archive") or []
    if archive:
        original = thread_row(db, session_id, "warmstart_original")
        if not db.scalar(select(Turn.id).where(Turn.thread_id == original.id).limit(1)):
            for position, turn in enumerate(archive):
                add_turn(db, cache, original, position, turn, job_id, None)

    db.execute(
        update(Participant).where(Participant.session_id == session_id, Participant.kind == "expert").values(panel_position=None)
    )
    for seat, expert in enumerate(state.get("experts") or []):
        participant_row(db, session_id, "expert", expert.get("role_name") or "", expert.get("role_description")).panel_position = seat

    db.execute(delete(MindMapNode).where(MindMapNode.session_id == session_id))
    db.flush()
    tree = (state.get("knowledge_base") or {}).get("tree")
    if tree:
        _add_node(db, session_id, tree, None, 0, by_citation)
    db.flush()


def _add_node(db: Db, session_id: str, node: dict, parent_id: Optional[int], position: int, by_citation):
    row = MindMapNode(
        session_id=session_id,
        parent_id=parent_id,
        position=position,
        name=node.get("name") or "",
        summary=node.get("synthesize_output"),
        summary_stale=bool(node.get("need_regenerate_synthesize_output", True)),
    )
    db.add(row)
    db.flush()
    for number in sorted({int(n) for n in node.get("content") or []}):
        if number in by_citation:
            db.add(MindMapEvidence(node_id=row.id, evidence_id=by_citation[number].id))
    for index, child in enumerate(node.get("children") or []):
        _add_node(db, session_id, child, row.id, index, by_citation)


# --------------------------------------------------------------------------- back to Co-STORM


def _turn_dict(turn: Turn) -> dict:
    return {
        "utterance": turn.text,
        "raw_utterance": turn.raw_text if turn.raw_text is not None else turn.text,
        "role": turn.participant.name,
        "role_description": turn.participant.description or "",
        "queries": [tq.query.text for tq in turn.queries],
        "utterance_type": turn.kind,
        "claim_to_make": turn.claim or "",
        "raw_retrieved_info": [info_dict(te.evidence) for te in turn.evidence],
        "cited_info": None,
    }


def _turns(db: Db, session_id: str, kind: str) -> List[Turn]:
    return list(
        db.scalars(
            select(Turn)
            .join(Thread)
            .where(Thread.session_id == session_id, Thread.kind == kind)
            .order_by(Turn.position)
            .options(
                selectinload(Turn.participant),
                selectinload(Turn.queries).selectinload(TurnQuery.query),
                selectinload(Turn.evidence).selectinload(TurnEvidence.evidence).options(*EVIDENCE_LOADS),
            )
        )
    )


def load_round_table(db: Db, session_id: str) -> dict:
    """Co-STORM's to_dict() shape, without runner_argument and lm_config."""
    conversation = _turns(db, session_id, "conversation")
    topic = conversation[0].text if conversation else ""
    archive = _turns(db, session_id, "warmstart_original")

    cited = list(db.scalars(evidence_query().where(Evidence.session_id == session_id, Evidence.citation.is_not(None))))
    infos = {str(e.citation): info_dict(e) for e in cited}
    hashes = {str(hash(Information.from_dict(info))): e.citation for e, info in zip(cited, infos.values())}
    by_id = {e.id: e.citation for e in cited}

    nodes = list(db.scalars(select(MindMapNode).where(MindMapNode.session_id == session_id).options(selectinload(MindMapNode.evidence))))
    children: Dict[Optional[int], List[MindMapNode]] = {}
    for node in nodes:
        children.setdefault(node.parent_id, []).append(node)

    def build(node: MindMapNode, parent_name: Optional[str]) -> dict:
        return {
            "name": node.name,
            "content": sorted(by_id[me.evidence_id] for me in node.evidence if me.evidence_id in by_id),
            "children": [build(c, node.name) for c in sorted(children.get(node.id, []), key=lambda n: n.position)],
            "parent": parent_name,
            "synthesize_output": node.summary,
            "need_regenerate_synthesize_output": node.summary_stale,
        }

    roots = children.get(None, [])
    tree = build(roots[0], None) if roots else {"name": "root", "content": [], "children": [], "parent": None}

    experts = sorted(
        db.scalars(
            select(Participant).where(
                Participant.session_id == session_id, Participant.kind == "expert", Participant.panel_position.is_not(None)
            )
        ),
        key=lambda p: p.panel_position,
    )
    return {
        "conversation_history": [_turn_dict(t) for t in conversation[1:]],
        "warmstart_conv_archive": [_turn_dict(t) for t in archive],
        "experts": [{"topic": topic, "role_name": p.name, "role_description": p.description or ""} for p in experts],
        "knowledge_base": {
            "topic": topic,
            "tree": tree,
            "info_uuid_to_info_dict": infos,
            "info_hash_to_uuid_dict": hashes,
        },
    }


def save_report(db: Db, session_id: str, markdown: str, at_turn: int, job_id: Optional[str]) -> Document:
    """A report is the round table's article, written at a turn; earlier ones are kept."""
    document = Document(session_id=session_id, job_id=job_id, kind="article", stage="final", at_turn=at_turn, markdown=markdown)
    db.add(document)
    db.flush()
    numbers = sorted({int(n) for n in CITATION.findall(markdown)})
    cited = {
        e.citation: e
        for e in db.scalars(select(Evidence).where(Evidence.session_id == session_id, Evidence.citation.in_(numbers or [-1])))
    }
    for number in numbers:
        if number in cited:
            evidence = cited[number]
            db.add(DocumentCitation(document_id=document.id, number=number, page_id=evidence.page_id, evidence_id=evidence.id))
    db.flush()
    return document
