"""STORM's stage outputs to rows, and rows back to the files STORM resumes from.

Upstream STORM hands stage results over only as files in its output folder, so a run
works in a scratch folder: finished stages are written there from the database before
the run, and each stage's output is imported right after the stage.

How an article maps onto the shared shape: the topic is the one user turn. Each
perspective is a participant with a research thread of questions (its turns) and
answers (the topic expert's turns, with their queries and evidence). Outlines and the
article are documents; the article's [n] point at pages.
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session as Db
from sqlalchemy.orm import selectinload

from .db import page_row, participant_row, query_row
from .evidence import EVIDENCE_LOADS, EvidenceCache, info_dict, page_info
from .models import (
    Document,
    DocumentCitation,
    Evidence,
    MindMapEvidence,
    Thread,
    Turn,
    TurnEvidence,
    TurnQuery,
)
from .round_table import thread_row

EXPERT_NAME = "Topic expert"

FILES = {
    "conversation_log": "conversation_log.json",
    "raw_search_results": "raw_search_results.json",
    "outline": "storm_gen_outline.txt",
    "draft_outline": "direct_gen_outline.txt",
    "article": "storm_gen_article.txt",
    "references": "url_to_info.json",
    "polished": "storm_gen_article_polished.txt",
    # Written by us: STORM renumbers the citations when it polishes, but only in memory.
    "polished_references": "url_to_info_polished.json",
}

CITATION = re.compile(r"\[(\d+)\]")


def split_perspective(text: str) -> tuple:
    """STORM's perspectives read "Name: what it focuses on"."""
    name, sep, description = (text or "").partition(":")
    return (name.strip(), description.strip()) if sep else (text.strip(), "")


def join_perspective(name: str, description: Optional[str]) -> str:
    return f"{name}: {description}" if description else name


# --------------------------------------------------------------------------- which stages are done


def done_stages(db: Db, session_id: str) -> set:
    done = set()
    researched = db.scalar(
        select(TurnEvidence.turn_id)
        .join(Turn, Turn.id == TurnEvidence.turn_id)
        .join(Thread, Thread.id == Turn.thread_id)
        .where(Thread.session_id == session_id, Thread.kind == "research")
        .limit(1)
    )
    if researched is not None:
        done.add("research")
    for kind, stage, name in (("outline", "final", "outline"), ("article", "draft", "article"), ("article", "final", "polish")):
        if _document(db, session_id, kind, stage) is not None:
            done.add(name)
    return done


def _document(db: Db, session_id: str, kind: str, stage: str) -> Optional[Document]:
    return db.scalar(
        select(Document)
        .where(Document.session_id == session_id, Document.kind == kind, Document.stage == stage)
        .order_by(Document.id.desc())
        .limit(1)
    )


def forget_research(db: Db, session_id: str):
    """Research is being redone: drop it and everything written from it."""
    db.execute(delete(Thread).where(Thread.session_id == session_id, Thread.kind == "research"))
    db.execute(delete(Document).where(Document.session_id == session_id))
    db.flush()
    _drop_unused_evidence(db, session_id)


def _drop_unused_evidence(db: Db, session_id: str):
    used = (
        exists().where(TurnEvidence.evidence_id == Evidence.id)
        | exists().where(MindMapEvidence.evidence_id == Evidence.id)
        | exists().where(DocumentCitation.evidence_id == Evidence.id)
    )
    db.execute(delete(Evidence).where(Evidence.session_id == session_id, ~used))


# --------------------------------------------------------------------------- stage outputs to rows


def import_research(db: Db, session_id: str, out: Path, job_id: Optional[str]):
    log = json.loads((out / FILES["conversation_log"]).read_text())
    db.execute(delete(Thread).where(Thread.session_id == session_id, Thread.kind == "research"))
    db.flush()
    cache = EvidenceCache(db, session_id)
    expert = participant_row(db, session_id, "expert", EXPERT_NAME)
    for index, item in enumerate(log):
        name, description = split_perspective(item.get("perspective", ""))
        perspective = participant_row(db, session_id, "perspective", name, description)
        thread = thread_row(db, session_id, "research", index, perspective.id)
        position = 0
        for dialogue in item.get("dlg_turns") or []:
            db.add(
                Turn(
                    thread_id=thread.id,
                    position=position,
                    participant_id=perspective.id,
                    job_id=job_id,
                    kind="Original Question",
                    text=dialogue.get("user_utterance") or "",
                )
            )
            answer = Turn(
                thread_id=thread.id,
                position=position + 1,
                participant_id=expert.id,
                job_id=job_id,
                kind="Potential Answer",
                text=dialogue.get("agent_utterance") or "",
            )
            db.add(answer)
            db.flush()
            seen = []
            for text in dialogue.get("search_queries") or []:
                query = query_row(db, session_id, text)
                if query is not None and query.id not in seen:
                    seen.append(query.id)
                    db.add(TurnQuery(turn_id=answer.id, position=len(seen) - 1, query_id=query.id))
            read = []
            for info in dialogue.get("search_results") or []:
                evidence = cache.get(info)
                if evidence is not None and evidence.id not in read:
                    read.append(evidence.id)
                    db.add(TurnEvidence(turn_id=answer.id, position=len(read) - 1, evidence_id=evidence.id))
            position += 2
    db.flush()


def _replace_document(db: Db, session_id: str, kind: str, stage: str, markdown: str, job_id) -> Document:
    db.execute(delete(Document).where(Document.session_id == session_id, Document.kind == kind, Document.stage == stage))
    document = Document(session_id=session_id, job_id=job_id, kind=kind, stage=stage, markdown=markdown)
    db.add(document)
    db.flush()
    return document


def import_outline(db: Db, session_id: str, out: Path, job_id: Optional[str]):
    draft = out / FILES["draft_outline"]
    if draft.exists():
        _replace_document(db, session_id, "outline", "draft", draft.read_text(), job_id)
    _replace_document(db, session_id, "outline", "final", (out / FILES["outline"]).read_text(), job_id)


def _page_evidence(db: Db, session_id: str, page_id: int) -> Optional[Evidence]:
    return db.scalar(
        select(Evidence).where(Evidence.session_id == session_id, Evidence.page_id == page_id).order_by(Evidence.id).limit(1)
    )


def import_article(db: Db, session_id: str, out: Path, job_id: Optional[str]):
    document = _replace_document(db, session_id, "article", "draft", (out / FILES["article"]).read_text(), job_id)
    references = json.loads((out / FILES["references"]).read_text())
    infos = references.get("url_to_info") or {}
    for url, number in (references.get("url_to_unified_index") or {}).items():
        page = page_row(db, url, (infos.get(url) or {}).get("title"))
        evidence = _page_evidence(db, session_id, page.id)
        db.add(
            DocumentCitation(
                document_id=document.id, number=int(number), page_id=page.id, evidence_id=evidence.id if evidence else None
            )
        )
    db.flush()


def _sections(markdown: str) -> Dict[tuple, List[int]]:
    """Citations per section, keyed by the section's heading path (headings repeat)."""
    out: Dict[tuple, List[int]] = {}
    path: List[str] = []
    for part in re.split(r"\n(?=#+ )", markdown):
        heading = part.split("\n", 1)[0].strip()
        level = len(heading) - len(heading.lstrip("#"))
        if level:
            path = path[: level - 1] + [heading.lstrip("#").strip()]
        key = tuple(path)
        while key in out:  # the same path twice: number the repeats
            key = key + ("again",)
        out[key] = [int(n) for n in CITATION.findall(part)]
    return out


def renumbering(draft: str, polished: str) -> Dict[int, int]:
    """How polishing renumbered the draft's citations: draft number → polished number.

    STORM polishes by adding a lead and renumbering every citation in order of first
    appearance; the sections themselves keep their text, though not always their order.
    So the citations of each section, matched by heading path, line up one to one.
    Sections that did not survive polishing unchanged are skipped: STORM rebuilds the
    article through a dict keyed by section name, so of two subsections with the same
    name only one is kept.
    """
    mapping: Dict[int, int] = {}
    before, after = _sections(draft), _sections(polished)
    for heading, numbers in before.items():
        polished_numbers = after.get(heading)
        if polished_numbers is None or len(polished_numbers) != len(numbers):
            continue
        for old, new in zip(numbers, polished_numbers):
            if mapping.setdefault(old, new) != new:
                raise ValueError(f"Citation [{old}] became both [{mapping[old]}] and [{new}].")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("Two draft citations became the same polished citation.")
    return mapping


def import_polished(db: Db, session_id: str, out: Path, job_id: Optional[str]):
    draft = _document(db, session_id, "article", "draft")
    markdown = (out / FILES["polished"]).read_text()
    document = _replace_document(db, session_id, "article", "final", markdown, job_id)
    references = out / FILES["polished_references"]
    if references.exists():
        # The index STORM held after polishing.
        index = json.loads(references.read_text())["url_to_unified_index"]
        for url, number in index.items():
            page = page_row(db, url)
            evidence = _page_evidence(db, session_id, page.id)
            db.add(DocumentCitation(document_id=document.id, number=int(number), page_id=page.id,
                                    evidence_id=evidence.id if evidence else None))
    elif draft is not None:
        _renumber_from_draft(db, draft, document)
    db.flush()


def _renumber_from_draft(db: Db, draft: Document, document: Document):
    mapping = renumbering(draft.markdown, document.markdown)
    for citation in draft.citations:
        if citation.number in mapping:
            db.add(DocumentCitation(document_id=document.id, number=mapping[citation.number],
                                    page_id=citation.page_id, evidence_id=citation.evidence_id))


def repair_polished_citations(db: Db, session_id: str) -> bool:
    """Articles polished before this fix carry the draft's numbering; renumber them."""
    draft = _document(db, session_id, "article", "draft")
    final = _document(db, session_id, "article", "final")
    if draft is None or final is None:
        return False
    db.execute(delete(DocumentCitation).where(DocumentCitation.document_id == final.id))
    db.flush()
    _renumber_from_draft(db, draft, final)
    db.flush()
    return True


# --------------------------------------------------------------------------- rows to the files STORM resumes from


def research_threads(db: Db, session_id: str) -> List[Thread]:
    return list(
        db.scalars(
            select(Thread)
            .where(Thread.session_id == session_id, Thread.kind == "research")
            .order_by(Thread.position)
            .options(
                selectinload(Thread.participant),
                selectinload(Thread.turns).options(
                    selectinload(Turn.queries).selectinload(TurnQuery.query),
                    selectinload(Turn.evidence).selectinload(TurnEvidence.evidence).options(*EVIDENCE_LOADS),
                ),
            )
        )
    )


def conversation_log(db: Db, session_id: str) -> list:
    log = []
    for thread in research_threads(db, session_id):
        turns = thread.turns
        dialogue = []
        for question, answer in zip(turns[0::2], turns[1::2]):
            dialogue.append(
                {
                    "agent_utterance": answer.text,
                    "user_utterance": question.text,
                    "search_queries": [tq.query.text for tq in answer.queries],
                    "search_results": [info_dict(te.evidence) for te in answer.evidence],
                }
            )
        perspective = thread.participant
        log.append({"perspective": join_perspective(perspective.name, perspective.description), "dlg_turns": dialogue})
    return log


def _session_pages(db: Db, session_id: str) -> Dict[int, List[Evidence]]:
    by_page: Dict[int, List[Evidence]] = {}
    for evidence in db.scalars(select(Evidence).where(Evidence.session_id == session_id).options(*EVIDENCE_LOADS)):
        by_page.setdefault(evidence.page_id, []).append(evidence)
    return by_page


def export_stages(db: Db, session_id: str, out: Path):
    """Write the finished stages where STORM looks for them."""
    out.mkdir(parents=True, exist_ok=True)
    done = done_stages(db, session_id)
    by_page = _session_pages(db, session_id)
    if "research" in done:
        (out / FILES["conversation_log"]).write_text(json.dumps(conversation_log(db, session_id)))
        raw = {evs[0].page.url: page_info(evs[0].page, evs) for evs in by_page.values()}
        (out / FILES["raw_search_results"]).write_text(json.dumps(raw))
    if "outline" in done:
        (out / FILES["outline"]).write_text(_document(db, session_id, "outline", "final").markdown)
        draft = _document(db, session_id, "outline", "draft")
        if draft is not None:
            (out / FILES["draft_outline"]).write_text(draft.markdown)
    if "article" in done:
        article = _document(db, session_id, "article", "draft")
        (out / FILES["article"]).write_text(article.markdown)
        index, infos = {}, {}
        for citation in article.citations:
            page = citation.page
            index[page.url] = citation.number
            infos[page.url] = page_info(page, by_page.get(page.id, []))
        (out / FILES["references"]).write_text(json.dumps({"url_to_unified_index": index, "url_to_info": infos}))
    if "polish" in done:
        (out / FILES["polished"]).write_text(_document(db, session_id, "article", "final").markdown)


def storm_has_research(out: Path) -> bool:
    """Whether STORM's research files hold any search result (a failed research has none)."""
    try:
        log = json.loads((out / FILES["conversation_log"]).read_text())
    except (OSError, ValueError):
        return False
    return any(turn.get("search_results") for item in log for turn in item.get("dlg_turns") or [])
