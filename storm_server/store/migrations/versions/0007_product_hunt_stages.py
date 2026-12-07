"""two-stage product hunt: stage tracking, shortlist status, user notes, pros/cons, sourced_at

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-04 16:30:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0007'
down_revision: Union[str, None] = '0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('ph_spec', schema=None) as batch_op:
        batch_op.add_column(sa.Column('stage', sa.String(length=24), server_default='discover', nullable=False))

    with op.batch_alter_table('ph_product', schema=None) as batch_op:
        batch_op.add_column(sa.Column('status', sa.String(length=24), server_default='candidate', nullable=False))
        batch_op.add_column(sa.Column('user_notes', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('pros', sa.JSON(), server_default='[]', nullable=False))
        batch_op.add_column(sa.Column('cons', sa.JSON(), server_default='[]', nullable=False))
        batch_op.add_column(sa.Column('sourced_at', sa.String(length=32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('ph_product', schema=None) as batch_op:
        batch_op.drop_column('sourced_at')
        batch_op.drop_column('cons')
        batch_op.drop_column('pros')
        batch_op.drop_column('user_notes')
        batch_op.drop_column('status')

    with op.batch_alter_table('ph_spec', schema=None) as batch_op:
        batch_op.drop_column('stage')
