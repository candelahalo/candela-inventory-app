"""suppliers: items supplied, and active / inactive

Revision ID: a7c3e1f9d5b2
Revises: f2a6c8e4b1d9
"""
from alembic import op
import sqlalchemy as sa

revision = 'a7c3e1f9d5b2'
down_revision = 'f2a6c8e4b1d9'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('suppliers', sa.Column('items', sa.Text(), nullable=True))
    op.add_column('suppliers', sa.Column('active', sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    op.drop_column('suppliers', 'active')
    op.drop_column('suppliers', 'items')
