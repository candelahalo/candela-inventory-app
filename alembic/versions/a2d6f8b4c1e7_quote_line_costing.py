"""quotation lines: costing sheet rate, shipping % and target margin

Revision ID: a2d6f8b4c1e7
Revises: f7b3d9a1c5e2
Create Date: 2026-12-23 11:30:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a2d6f8b4c1e7'
down_revision = 'f7b3d9a1c5e2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('quotation_items', sa.Column('fx_rate', sa.Float(), nullable=True))
    op.add_column('quotation_items', sa.Column('ship_pct', sa.Float(), nullable=True))
    op.add_column('quotation_items', sa.Column('target_margin', sa.Float(), nullable=True))


def downgrade():
    op.drop_column('quotation_items', 'target_margin')
    op.drop_column('quotation_items', 'ship_pct')
    op.drop_column('quotation_items', 'fx_rate')
