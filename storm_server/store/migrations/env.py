"""Alembic environment: runs on the connection Database.migrate() passes in."""

from alembic import context
from sqlalchemy import create_engine

from storm_server.store.models import Base

config = context.config
target_metadata = Base.metadata


def run(connection):
    # SQLite changes most things by copying the table, which needs batch mode.
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


connection = config.attributes.get("connection")
if connection is not None:
    run(connection)
else:
    with create_engine(config.get_main_option("sqlalchemy.url")).connect() as fresh:
        run(fresh)
