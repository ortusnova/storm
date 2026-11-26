"""Saving a document's visual version. Reading it back is store/read.py."""

from typing import List

from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from .db import model_row
from .models import Visual, VisualBlock, VisualSection


def save_visual(db: Db, document_id: int, sections: List[dict], model_spec: str, job_id, title: str = "") -> Visual:
    """The visual version of a document, replacing the one it had. `sections` as made by visual.make_visual."""
    existing = db.scalar(select(Visual).where(Visual.document_id == document_id))
    if existing is not None:
        db.delete(existing)
        db.flush()
    visual = Visual(document_id=document_id, job_id=job_id, model_id=model_row(db, model_spec).id, title=title or None)
    for s, section in enumerate(sections):
        row = VisualSection(position=s, title=section["title"], gist=section["gist"])
        row.blocks = [
            VisualBlock(
                position=b,
                subsection=block["subsection"],
                format=block["format"],
                why=block["why"],
                data=block["data"],
                original=block["original"],
            )
            for b, block in enumerate(section["blocks"])
        ]
        visual.sections.append(row)
    db.add(visual)
    db.flush()
    return visual
