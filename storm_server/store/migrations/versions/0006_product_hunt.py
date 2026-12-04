"""product hunt mode and normalized tables

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-03 17:45:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0006'
down_revision: Union[str, None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('session', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_session_kind'), type_='check')
        batch_op.create_check_constraint(op.f('ck_session_kind'), "kind IN ('round_table', 'article', 'product_hunt')")
        batch_op.add_column(sa.Column('domain_mode', sa.String(length=24), nullable=True))

    with op.batch_alter_table('participant', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_participant_kind'), type_='check')
        batch_op.create_check_constraint(
            op.f('ck_participant_kind'),
            "kind IN ('user', 'moderator', 'expert', 'perspective', 'assistant')",
        )

    with op.batch_alter_table('document', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_document_kind'), type_='check')
        batch_op.create_check_constraint(op.f('ck_document_kind'), "kind IN ('outline', 'article', 'product_report')")

    op.create_table(
        'geo_cache',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('query_key', sa.Text(), nullable=False),
        sa.Column('lat', sa.Float(), nullable=False),
        sa.Column('lng', sa.Float(), nullable=False),
        sa.Column('formatted_address', sa.Text(), nullable=True),
        sa.Column('state_code', sa.String(length=16), nullable=True),
        sa.Column('country_code', sa.String(length=8), nullable=True),
        sa.Column('created_at', sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_geo_cache')),
        sa.UniqueConstraint('query_key', name=op.f('uq_geo_cache_query_key')),
    )

    op.create_table(
        'ph_spec',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('session_id', sa.String(length=120), nullable=False),
        sa.Column('turn_position', sa.Integer(), nullable=False),
        sa.Column('domain_mode', sa.String(length=24), nullable=False),
        sa.Column('category', sa.Text(), nullable=False),
        sa.Column('constraints', sa.JSON(), nullable=False),
        sa.Column('spec_columns', sa.JSON(), nullable=False),
        sa.Column('geo_anchor', sa.Text(), nullable=True),
        sa.Column('geo_lat', sa.Float(), nullable=True),
        sa.Column('geo_lng', sa.Float(), nullable=True),
        sa.Column('radius_miles', sa.Float(), nullable=True),
        sa.Column('created_at', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(['session_id'], ['session.id'], name=op.f('fk_ph_spec_session_id_session'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_ph_spec')),
    )
    with op.batch_alter_table('ph_spec', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_ph_spec_session_id'), ['session_id'], unique=False)

    op.create_table(
        'ph_product',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('session_id', sa.String(length=120), nullable=False),
        sa.Column('brand', sa.Text(), nullable=False),
        sa.Column('model_name', sa.Text(), nullable=False),
        sa.Column('model_number', sa.Text(), nullable=True),
        sa.Column('mpn', sa.Text(), nullable=True),
        sa.Column('upc_ean', sa.String(length=64), nullable=True),
        sa.Column('category', sa.Text(), nullable=True),
        sa.Column('msrp', sa.Float(), nullable=True),
        sa.Column('currency', sa.String(length=8), server_default='USD', nullable=False),
        sa.Column('specs', sa.JSON(), nullable=False),
        sa.Column('spec_page_id', sa.Integer(), nullable=True),
        sa.Column('summary', sa.Text(), nullable=True),
        sa.Column('created_at', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(['session_id'], ['session.id'], name=op.f('fk_ph_product_session_id_session'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['spec_page_id'], ['page.id'], name=op.f('fk_ph_product_spec_page_id_page'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_ph_product')),
    )
    with op.batch_alter_table('ph_product', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_ph_product_session_id'), ['session_id'], unique=False)

    op.create_table(
        'ph_vendor',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('session_id', sa.String(length=120), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('vendor_type', sa.String(length=32), nullable=False),
        sa.Column('website', sa.Text(), nullable=True),
        sa.Column('phone', sa.String(length=64), nullable=True),
        sa.Column('address', sa.Text(), nullable=True),
        sa.Column('city', sa.Text(), nullable=True),
        sa.Column('state', sa.String(length=32), nullable=True),
        sa.Column('lat', sa.Float(), nullable=True),
        sa.Column('lng', sa.Float(), nullable=True),
        sa.Column('rating', sa.Float(), nullable=True),
        sa.Column('review_count', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(['session_id'], ['session.id'], name=op.f('fk_ph_vendor_session_id_session'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_ph_vendor')),
    )
    with op.batch_alter_table('ph_vendor', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_ph_vendor_session_id'), ['session_id'], unique=False)

    op.create_table(
        'ph_listing',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('session_id', sa.String(length=120), nullable=False),
        sa.Column('product_id', sa.Integer(), nullable=True),
        sa.Column('vendor_id', sa.Integer(), nullable=True),
        sa.Column('page_id', sa.Integer(), nullable=True),
        sa.Column('raw_title', sa.Text(), nullable=False),
        sa.Column('url', sa.Text(), nullable=False),
        sa.Column('listed_price', sa.Float(), nullable=True),
        sa.Column('price_type', sa.String(length=24), server_default='fixed', nullable=False),
        sa.Column('shipping_cost', sa.Float(), nullable=True),
        sa.Column('landed_price', sa.Float(), nullable=True),
        sa.Column('currency', sa.String(length=8), server_default='USD', nullable=False),
        sa.Column('moq', sa.Integer(), nullable=True),
        sa.Column('stock_status', sa.String(length=24), server_default='unknown', nullable=False),
        sa.Column('condition', sa.String(length=24), server_default='new', nullable=False),
        sa.Column('fulfillment', sa.String(length=32), nullable=True),
        sa.Column('distance_miles', sa.Float(), nullable=True),
        sa.Column('vin_or_sku', sa.String(length=120), nullable=True),
        sa.Column('extracted_specs', sa.JSON(), nullable=False),
        sa.Column('extraction_method', sa.String(length=32), server_default='llm_markdown', nullable=False),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('scraped_at', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(['page_id'], ['page.id'], name=op.f('fk_ph_listing_page_id_page'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['product_id'], ['ph_product.id'], name=op.f('fk_ph_listing_product_id_ph_product'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['session_id'], ['session.id'], name=op.f('fk_ph_listing_session_id_session'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['vendor_id'], ['ph_vendor.id'], name=op.f('fk_ph_listing_vendor_id_ph_vendor'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_ph_listing')),
    )
    with op.batch_alter_table('ph_listing', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_ph_listing_product_id'), ['product_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_ph_listing_session_id'), ['session_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_ph_listing_vendor_id'), ['vendor_id'], unique=False)


def downgrade() -> None:
    op.drop_table('ph_listing')
    op.drop_table('ph_vendor')
    op.drop_table('ph_product')
    op.drop_table('ph_spec')
    op.drop_table('geo_cache')

    with op.batch_alter_table('document', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_document_kind'), type_='check')
        batch_op.create_check_constraint(op.f('ck_document_kind'), "kind IN ('outline', 'article')")

    with op.batch_alter_table('participant', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_participant_kind'), type_='check')
        batch_op.create_check_constraint(
            op.f('ck_participant_kind'),
            "kind IN ('user', 'moderator', 'expert', 'perspective')",
        )

    with op.batch_alter_table('session', schema=None) as batch_op:
        batch_op.drop_column('domain_mode')
        batch_op.drop_constraint(op.f('ck_session_kind'), type_='check')
        batch_op.create_check_constraint(op.f('ck_session_kind'), "kind IN ('round_table', 'article')")
