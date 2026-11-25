"""client purchase order on a project: number, date and its files

Revision ID: b8d4f0a2c6e9
Revises: a6c2e8f4b0d3
Create Date: 2026-11-25 13:00:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b8d4f0a2c6e9'
down_revision = 'a6c2e8f4b0d3'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('projects', sa.Column('client_po_number', sa.String(length=80), nullable=True))
    op.add_column('projects', sa.Column('client_po_date', sa.DateTime(), nullable=True))
    op.create_table(
        'client_po_files',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('project_id', sa.Integer(), sa.ForeignKey('projects.id', ondelete='CASCADE'), nullable=False),
        sa.Column('filename', sa.String(length=255), nullable=False),
        sa.Column('path', sa.String(length=500), nullable=False),
        sa.Column('size', sa.Integer(), nullable=True),
        sa.Column('uploaded_by', sa.String(length=80), nullable=True),
        sa.Column('uploaded_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_client_po_files_id', 'client_po_files', ['id'])
    op.create_index('ix_client_po_files_project_id', 'client_po_files', ['project_id'])


def downgrade():
    op.drop_index('ix_client_po_files_project_id', table_name='client_po_files')
    op.drop_index('ix_client_po_files_id', table_name='client_po_files')
    op.drop_table('client_po_files')
    with op.batch_alter_table('projects') as b:
        b.drop_column('client_po_date')
        b.drop_column('client_po_number')
