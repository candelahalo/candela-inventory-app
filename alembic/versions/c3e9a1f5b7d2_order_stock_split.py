"""supplier order: the supplier's confirmation / invoice PDF, and the part of
each line that goes to stock instead of the project

Revision ID: c3e9a1f5b7d2
Revises: b8d4f0a2c6e9
Create Date: 2026-12-08 15:00:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c3e9a1f5b7d2'
down_revision = 'b8d4f0a2c6e9'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('purchase_order_items', sa.Column('stock_qty', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('purchase_orders', sa.Column('supplier_doc_name', sa.String(length=255), nullable=True))
    op.add_column('purchase_orders', sa.Column('supplier_doc_path', sa.String(length=500), nullable=True))


def downgrade():
    op.drop_column('purchase_orders', 'supplier_doc_path')
    op.drop_column('purchase_orders', 'supplier_doc_name')
    op.drop_column('purchase_order_items', 'stock_qty')
