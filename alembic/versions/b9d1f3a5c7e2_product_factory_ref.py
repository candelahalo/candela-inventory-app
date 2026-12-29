"""products: factory reference - the maker's own name / model (e.g. Cevon SOPHIA PLUS SP01), for staff only

Revision ID: b9d1f3a5c7e2
Revises: a7c3e1f9d5b2
"""
from alembic import op
import sqlalchemy as sa

revision = 'b9d1f3a5c7e2'
down_revision = 'a7c3e1f9d5b2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('products', sa.Column('factory_ref', sa.String(length=255), nullable=True))


def downgrade():
    op.drop_column('products', 'factory_ref')
