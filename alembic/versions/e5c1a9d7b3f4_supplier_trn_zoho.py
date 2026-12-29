"""suppliers: TRN (VAT number) and the Zoho contact id, for the Zoho vendor import

Revision ID: e5c1a9d7b3f4
Revises: d3a7e9b1f5c2
"""
from alembic import op
import sqlalchemy as sa

revision = 'e5c1a9d7b3f4'
down_revision = 'd3a7e9b1f5c2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('suppliers', sa.Column('trn', sa.String(length=30), nullable=True))
    op.add_column('suppliers', sa.Column('zoho_id', sa.String(length=40), nullable=True))


def downgrade():
    op.drop_column('suppliers', 'zoho_id')
    op.drop_column('suppliers', 'trn')
