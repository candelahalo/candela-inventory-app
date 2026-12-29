"""purchase_order_items.kit_id: a part line ordered for a kit (KRILL M FIXED -> TL frame + module)

Revision ID: a1c5e9b3d7f2
Revises: f9b3d7e1a5c4
"""
from alembic import op
import sqlalchemy as sa

revision = 'a1c5e9b3d7f2'
down_revision = 'f9b3d7e1a5c4'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('purchase_order_items', sa.Column('kit_id', sa.Integer(), sa.ForeignKey('products.id'), nullable=True))


def downgrade():
    op.drop_column('purchase_order_items', 'kit_id')
