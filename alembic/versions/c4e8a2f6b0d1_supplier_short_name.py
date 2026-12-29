"""suppliers: short name (e.g. COLORS for YANGZHOU HUACAI OPTO CO.,LTD)

Revision ID: c4e8a2f6b0d1
Revises: b9d1f3a5c7e2
"""
from alembic import op
import sqlalchemy as sa

revision = 'c4e8a2f6b0d1'
down_revision = 'b9d1f3a5c7e2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('suppliers', sa.Column('short_name', sa.String(length=60), nullable=True))


def downgrade():
    op.drop_column('suppliers', 'short_name')
