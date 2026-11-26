"""output style and visual output

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-26 11:31:27.741192
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0002'
down_revision: Union[str, None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('visual',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('document_id', sa.Integer(), nullable=False),
    sa.Column('job_id', sa.String(length=32), nullable=True),
    sa.Column('model_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.String(length=32), nullable=False),
    sa.ForeignKeyConstraint(['document_id'], ['document.id'], name=op.f('fk_visual_document_id_document'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['job_id'], ['job.id'], name=op.f('fk_visual_job_id_job'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['model_id'], ['model.id'], name=op.f('fk_visual_model_id_model')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_visual')),
    sa.UniqueConstraint('document_id', name=op.f('uq_visual_document_id'))
    )
    op.create_table('visual_section',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('visual_id', sa.Integer(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('title', sa.Text(), nullable=False),
    sa.Column('gist', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['visual_id'], ['visual.id'], name=op.f('fk_visual_section_visual_id_visual'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_visual_section')),
    sa.UniqueConstraint('visual_id', 'position', name=op.f('uq_visual_section_visual_id_position'))
    )
    op.create_table('visual_block',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('section_id', sa.Integer(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('subsection', sa.Text(), nullable=False),
    sa.Column('format', sa.String(length=20), nullable=False),
    sa.Column('why', sa.Text(), nullable=False),
    sa.Column('data', sa.JSON(), nullable=False),
    sa.Column('original', sa.Text(), nullable=False),
    sa.CheckConstraint("format IN ('lead', 'flowchart', 'tree', 'concept_map', 'comparison', 'evidence', 'bullets', 'hub', 'callout', 'text')", name=op.f('ck_visual_block_format')),
    sa.ForeignKeyConstraint(['section_id'], ['visual_section.id'], name=op.f('fk_visual_block_section_id_visual_section'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_visual_block')),
    sa.UniqueConstraint('section_id', 'position', name=op.f('uq_visual_block_section_id_position'))
    )
    with op.batch_alter_table('session', schema=None) as batch_op:
        batch_op.add_column(sa.Column('output_style', sa.String(length=20), server_default='article', nullable=False))
        batch_op.create_check_constraint(op.f('ck_session_output_style'), "output_style IN ('article', 'visual')")



def downgrade() -> None:
    with op.batch_alter_table('session', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_session_output_style'), type_='check')
        batch_op.drop_column('output_style')

    op.drop_table('visual_block')
    op.drop_table('visual_section')
    op.drop_table('visual')
