"""product_parts: a kit (e.g. HALO KRILL M) made of parts (trimless frame + CPM 60 module)

Revision ID: f9b3d7e1a5c4
Revises: e8a4c0f2d6b1
"""
from alembic import op
import sqlalchemy as sa

revision = 'f9b3d7e1a5c4'
down_revision = 'e8a4c0f2d6b1'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'product_parts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('kit_id', sa.Integer(), sa.ForeignKey('products.id'), nullable=False),
        sa.Column('part_id', sa.Integer(), sa.ForeignKey('products.id'), nullable=False),
        sa.Column('qty', sa.Float(), nullable=False, server_default='1'),
    )
    op.create_index('ix_product_parts_kit_id', 'product_parts', ['kit_id'])
    op.create_index('ix_product_parts_part_id', 'product_parts', ['part_id'])


def downgrade():
    op.drop_index('ix_product_parts_part_id', table_name='product_parts')
    op.drop_index('ix_product_parts_kit_id', table_name='product_parts')
    op.drop_table('product_parts')
