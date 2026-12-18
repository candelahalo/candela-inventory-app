"""quotation lines: supplier, supplier's reference and supplier price (from the costing sheet)

Revision ID: f7b3d9a1c5e2
Revises: e4b8d2f6a1c3
Create Date: 2026-12-18 16:00:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f7b3d9a1c5e2'
down_revision = 'e4b8d2f6a1c3'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('quotation_items', sa.Column('supplier', sa.String(length=120), nullable=True))
    op.add_column('quotation_items', sa.Column('supplier_ref', sa.String(length=255), nullable=True))
    op.add_column('quotation_items', sa.Column('supplier_price', sa.Float(), nullable=True))
    op.add_column('quotation_items', sa.Column('supplier_currency', sa.String(length=3), nullable=True))


def downgrade():
    op.drop_column('quotation_items', 'supplier_currency')
    op.drop_column('quotation_items', 'supplier_price')
    op.drop_column('quotation_items', 'supplier_ref')
    op.drop_column('quotation_items', 'supplier')
