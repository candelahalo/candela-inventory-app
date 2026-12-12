"""company / staff / vehicle documents with expiry dates

Revision ID: d5f1b3c7e9a4
Revises: c3e9a1f5b7d2
Create Date: 2026-12-12 15:00:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd5f1b3c7e9a4'
down_revision = 'c3e9a1f5b7d2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'company_documents',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('category', sa.String(length=20), nullable=False, server_default='company'),
        sa.Column('doc_type', sa.String(length=120), nullable=False),
        sa.Column('holder', sa.String(length=255), nullable=True),
        sa.Column('number', sa.String(length=120), nullable=True),
        sa.Column('issue_date', sa.Date(), nullable=True),
        sa.Column('expiry_date', sa.Date(), nullable=True),
        sa.Column('remind_days', sa.Integer(), nullable=False, server_default='30'),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('filename', sa.String(length=255), nullable=True),
        sa.Column('path', sa.String(length=500), nullable=True),
        sa.Column('updated_by', sa.String(length=80), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_company_documents_id', 'company_documents', ['id'])
    op.create_index('ix_company_documents_category', 'company_documents', ['category'])
    op.create_index('ix_company_documents_expiry_date', 'company_documents', ['expiry_date'])


def downgrade():
    op.drop_index('ix_company_documents_expiry_date', table_name='company_documents')
    op.drop_index('ix_company_documents_category', table_name='company_documents')
    op.drop_index('ix_company_documents_id', table_name='company_documents')
    op.drop_table('company_documents')
