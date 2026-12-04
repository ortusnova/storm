"""Where the database lives, how it is opened and migrated, and the get-or-create helpers."""

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

# Alembic logs its plugins at INFO while it is imported.
for _name in ("alembic", "alembic.runtime.migration", "alembic.runtime.plugins"):
    logging.getLogger(_name).setLevel(logging.WARNING)

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.runtime.migration import MigrationContext  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import create_engine, delete, event, exists, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session as Db
from sqlalchemy.orm import sessionmaker

from .canonical import canonical_url, normalize_text, text_hash
from .models import (
    DocumentCitation,
    Evidence,
    EvidencePassage,
    Model,
    Page,
    Participant,
    Passage,
    PhListing,
    PhProduct,
    Query,
    Question,
)

HERE = Path(__file__).resolve().parent


def data_dir() -> Path:
    return Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "storm"


def state_dir() -> Path:
    return Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "storm"


def default_db_path() -> Path:
    return Path(os.getenv("STORM_DB") or data_dir() / "storm.db")


def log_dir() -> Path:
    return Path(os.getenv("STORM_LOG_DIR") or state_dir() / "log")


def _sqlite_pragmas(dbapi_connection, _record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys = ON")
    cursor.execute("PRAGMA journal_mode = WAL")
    cursor.execute("PRAGMA synchronous = NORMAL")
    cursor.execute("PRAGMA busy_timeout = 10000")
    cursor.close()


def _row_counts(connection) -> dict:
    tables = connection.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_alembic_%' "
        "AND name != 'alembic_version'"
    ).scalars().all()
    return {t: connection.exec_driver_sql(f'SELECT COUNT(*) FROM "{t}"').scalar() for t in tables}


def alembic_config(url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(HERE / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


class Database:
    """One SQLite file. Worker threads and the event loop each use short sessions."""

    def __init__(self, path: Optional[Path] = None, migrate: bool = True):
        self.path = Path(path or default_db_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.url = f"sqlite:///{self.path}"
        self.engine: Engine = create_engine(self.url, connect_args={"check_same_thread": False, "timeout": 30})
        event.listen(self.engine, "connect", _sqlite_pragmas)
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)
        #: SQLite has one writer at a time; taking turns here avoids lock timeouts.
        self._write_lock = threading.RLock()
        if migrate:
            self.migrate()

    def migrate(self):
        config = alembic_config(self.url)
        with self.engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
        head = ScriptDirectory.from_config(config).get_current_head()
        backup = self._backup(current, head) if current is not None and current != head else None
        with self.engine.connect() as connection:
            # SQLite changes most things by copying the table and dropping the original. With
            # foreign keys on, dropping a table deletes the rows of every table that cascades
            # from it, which once emptied a whole history. Alembic's batch mode needs them off.
            connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
            connection.commit()
            try:
                if connection.exec_driver_sql("PRAGMA foreign_keys").scalar():
                    raise RuntimeError("Could not turn foreign keys off for the migration.")
                before = _row_counts(connection)
                connection.commit()
                with connection.begin():
                    config.attributes["connection"] = connection
                    command.upgrade(config, "head")
                after = _row_counts(connection)
                connection.commit()
                lost = {t: (n, after.get(t)) for t, n in before.items() if t in after and after[t] < n}
                if lost:
                    raise RuntimeError(
                        f"The migration to {head} lost rows ({lost}). The database before it is kept as {backup}."
                    )
            finally:
                connection.exec_driver_sql("PRAGMA foreign_keys = ON")
                connection.commit()

    def _backup(self, current: str, head: str) -> Path:
        """A copy of the database as it is before a migration, kept next to it."""
        target = self.path.with_name(f"{self.path.name}.bak-{current}-before-{head}")
        if not target.exists():
            source, copy = sqlite3.connect(self.path), sqlite3.connect(target)
            try:
                source.backup(copy)
            finally:
                copy.close()
                source.close()
        return target

    @contextmanager
    def read(self) -> Iterator[Db]:
        with self._sessions() as db:
            yield db

    @contextmanager
    def write(self) -> Iterator[Db]:
        """One transaction: committed when the block ends, rolled back if it raises."""
        with self._write_lock, self._sessions() as db:
            with db.begin():
                yield db


# --------------------------------------------------------------------------- get or create


def model_row(db: Db, spec: str) -> Model:
    provider, _, name = spec.partition("/")
    if not name:
        raise ValueError(f"A model is stored as provider/model, not {spec!r}.")
    row = db.scalar(select(Model).where(Model.provider == provider, Model.name == name))
    if row is None:
        row = Model(provider=provider, name=name)
        db.add(row)
        db.flush()
    return row


def page_row(db: Db, url: str, title: Optional[str] = None) -> Page:
    canonical = canonical_url(url)
    row = db.scalar(select(Page).where(Page.canonical_url == canonical))
    if row is None:
        row = Page(canonical_url=canonical, url=url, title=title or None)
        db.add(row)
        db.flush()
    elif title and not row.title:
        row.title = title
    return row


def passage_row(db: Db, page: Page, text: str) -> Passage:
    digest = text_hash(text)
    row = db.scalar(select(Passage).where(Passage.page_id == page.id, Passage.text_hash == digest))
    if row is None:
        row = Passage(page_id=page.id, text=text, text_hash=digest)
        db.add(row)
        db.flush()
    return row


def question_row(db: Db, session_id: str, text: Optional[str]) -> Optional[Question]:
    text = normalize_text(text or "")
    if not text:
        return None
    row = db.scalar(select(Question).where(Question.session_id == session_id, Question.text == text))
    if row is None:
        row = Question(session_id=session_id, text=text)
        db.add(row)
        db.flush()
    return row


def query_row(db: Db, session_id: str, text: Optional[str]) -> Optional[Query]:
    text = normalize_text(text or "")
    if not text:
        return None
    row = db.scalar(select(Query).where(Query.session_id == session_id, Query.text == text))
    if row is None:
        row = Query(session_id=session_id, text=text)
        db.add(row)
        db.flush()
    return row


def participant_row(db: Db, session_id: str, kind: str, name: str, description: Optional[str] = None) -> Participant:
    row = db.scalar(
        select(Participant).where(Participant.session_id == session_id, Participant.kind == kind, Participant.name == name)
    )
    if row is None:
        row = Participant(session_id=session_id, kind=kind, name=name, description=description or None)
        db.add(row)
        db.flush()
    elif description and description != row.description:
        row.description = description
    return row


def remove_unused_pages(db: Db):
    """Pages and passages no session refers to any more (after deleting a session)."""
    used_passage = exists().where(EvidencePassage.passage_id == Passage.id)
    db.execute(delete(Passage).where(~used_passage))
    used_page = (
        exists().where(Evidence.page_id == Page.id)
        | exists().where(DocumentCitation.page_id == Page.id)
        | exists().where(Passage.page_id == Page.id)
        | exists().where(PhProduct.spec_page_id == Page.id)
        | exists().where(PhListing.page_id == Page.id)
    )
    db.execute(delete(Page).where(~used_page))
