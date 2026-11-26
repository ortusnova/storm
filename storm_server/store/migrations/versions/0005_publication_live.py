"""publication live

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-26 13:19:19.319574
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0005'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('publication', schema=None) as batch_op:
        batch_op.add_column(sa.Column('live', sa.Boolean(), server_default='1', nullable=False))
        batch_op.add_column(sa.Column('removed_at', sa.String(length=32), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('publication', schema=None) as batch_op:
        batch_op.drop_column('removed_at')
        batch_op.drop_column('live')

