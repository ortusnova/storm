"""The engines' `Information` (a page, passages, and the question/query that found them)
to evidence rows and back. Both engines share this, so a finding is stored once."""

from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session as Db
from sqlalchemy.orm import selectinload

from .canonical import identity_hash, text_hash
from .db import page_row, passage_row, query_row, question_row
from .models import Evidence, EvidencePassage, Page


class EvidenceCache:
    """Evidence already resolved in this transaction, by identity."""

    def __init__(self, db: Db, session_id: str):
        self.db = db
        self.session_id = session_id
        self.by_identity: Dict[str, Evidence] = {}

    def get(self, info: dict) -> Optional[Evidence]:
        """The evidence row for an Information dict, created if new. None if it has no page."""
        url = info.get("url")
        if not url:
            return None
        snippets = [s for s in (info.get("snippets") or []) if s and s.strip()]
        meta = info.get("meta") or {}
        page = page_row(self.db, url, info.get("title"))
        question = question_row(self.db, self.session_id, meta.get("question"))
        query = query_row(self.db, self.session_id, meta.get("query"))
        identity = identity_hash(
            [page.id, *sorted({text_hash(s) for s in snippets}), question.text if question else "", query.text if query else ""]
        )
        if identity in self.by_identity:
            return self.by_identity[identity]
        row = self.db.scalar(select(Evidence).where(Evidence.session_id == self.session_id, Evidence.identity == identity))
        if row is None:
            row = Evidence(
                session_id=self.session_id,
                page_id=page.id,
                question_id=question.id if question else None,
                query_id=query.id if query else None,
                description=info.get("description") or None,
                identity=identity,
            )
            self.db.add(row)
            self.db.flush()
            seen = set()
            for position, snippet in enumerate(snippets):
                passage = passage_row(self.db, page, snippet)
                if passage.id in seen:
                    continue
                seen.add(passage.id)
                self.db.add(EvidencePassage(evidence_id=row.id, position=len(seen) - 1, passage_id=passage.id))
            self.db.flush()
        self.by_identity[identity] = row
        return row


#: What info_dict() reads, to load up front.
EVIDENCE_LOADS = (
    selectinload(Evidence.page),
    selectinload(Evidence.question),
    selectinload(Evidence.query),
    selectinload(Evidence.passages).selectinload(EvidencePassage.passage),
)


def evidence_query():
    return select(Evidence).options(*EVIDENCE_LOADS)


def info_dict(evidence: Evidence, citation: Optional[int] = None) -> dict:
    """The Information dict the engines read."""
    meta = {}
    if evidence.question is not None:
        meta["question"] = evidence.question.text
    if evidence.query is not None:
        meta["query"] = evidence.query.text
    return {
        "url": evidence.page.url,
        "title": evidence.page.title or "",
        "description": evidence.description or "",
        "snippets": [ep.passage.text for ep in evidence.passages],
        "meta": meta,
        "citation_uuid": citation if citation is not None else (evidence.citation if evidence.citation is not None else -1),
    }


def page_info(page: Page, evidence: List[Evidence]) -> dict:
    """One Information per page with every passage found on it, as STORM's tables hold it."""
    snippets: List[str] = []
    descriptions = [e.description for e in evidence if e.description]
    for e in evidence:
        for ep in e.passages:
            if ep.passage.text not in snippets:
                snippets.append(ep.passage.text)
    return {
        "url": page.url,
        "title": page.title or "",
        "description": descriptions[0] if descriptions else "",
        "snippets": snippets,
        "meta": {},
        "citation_uuid": -1,
    }
