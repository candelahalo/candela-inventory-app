"""company documents: company, issued by, other numbers, renewal fee, repeating due date

Revision ID: b5e1c7d3f9a2
Revises: a2d6f8b4c1e7
Create Date: 2026-12-23 12:40:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b5e1c7d3f9a2'
down_revision = 'a2d6f8b4c1e7'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('company_documents', sa.Column('company', sa.String(length=120), nullable=True))
    op.add_column('company_documents', sa.Column('issued_by', sa.String(length=120), nullable=True))
    op.add_column('company_documents', sa.Column('extra', sa.JSON(), nullable=True))
    op.add_column('company_documents', sa.Column('renewal_fee', sa.Float(), nullable=True))
    op.add_column('company_documents', sa.Column('repeat_months', sa.Integer(), nullable=True))


def downgrade():
    op.drop_column('company_documents', 'repeat_months')
    op.drop_column('company_documents', 'renewal_fee')
    op.drop_column('company_documents', 'extra')
    op.drop_column('company_documents', 'issued_by')
    op.drop_column('company_documents', 'company')
