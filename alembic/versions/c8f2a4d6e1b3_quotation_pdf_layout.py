"""quotations: pdf layout (classic / detailed); quotation lines: discount as an amount

Revision ID: c8f2a4d6e1b3
Revises: b5e1c7d3f9a2
Create Date: 2026-12-23 17:40:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c8f2a4d6e1b3'
down_revision = 'b5e1c7d3f9a2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('quotations', sa.Column('pdf_layout', sa.String(length=20), nullable=True))
    op.add_column('quotation_items', sa.Column('discount_amount', sa.Float(), nullable=True))


def downgrade():
    op.drop_column('quotation_items', 'discount_amount')
    op.drop_column('quotations', 'pdf_layout')
