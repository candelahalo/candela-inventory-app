"""suppliers and their documents; filled with the supplier names already on products and orders

Revision ID: d3a7e9b1f5c2
Revises: c8f2a4d6e1b3
Create Date: 2026-12-28 17:00:00

"""
from datetime import datetime

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd3a7e9b1f5c2'
down_revision = 'c8f2a4d6e1b3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'suppliers',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('contact_person', sa.String(length=255)),
        sa.Column('email', sa.String(length=255)),
        sa.Column('phone', sa.String(length=80)),
        sa.Column('country', sa.String(length=80)),
        sa.Column('region', sa.String(length=20)),
        sa.Column('website', sa.String(length=255)),
        sa.Column('address', sa.Text()),
        sa.Column('brands', sa.Text()),
        sa.Column('currency', sa.String(length=3)),
        sa.Column('payment_terms', sa.String(length=255)),
        sa.Column('lead_time', sa.String(length=120)),
        sa.Column('incoterm', sa.String(length=40)),
        sa.Column('bank_name', sa.String(length=255)),
        sa.Column('account_name', sa.String(length=255)),
        sa.Column('iban', sa.String(length=60)),
        sa.Column('swift', sa.String(length=20)),
        sa.Column('notes', sa.Text()),
        sa.Column('created_at', sa.DateTime()),
        sa.Column('updated_at', sa.DateTime()),
    )
    op.create_index('ix_suppliers_id', 'suppliers', ['id'])
    op.create_index('ix_suppliers_name', 'suppliers', ['name'], unique=True)
    op.create_table(
        'supplier_documents',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('supplier_id', sa.Integer(), sa.ForeignKey('suppliers.id', ondelete='CASCADE'), nullable=False),
        sa.Column('title', sa.String(length=255)),
        sa.Column('filename', sa.String(length=255), nullable=False),
        sa.Column('file_path', sa.String(length=255), nullable=False),
        sa.Column('uploaded_by', sa.String(length=80)),
        sa.Column('uploaded_at', sa.DateTime()),
    )
    op.create_index('ix_supplier_documents_id', 'supplier_documents', ['id'])
    op.create_index('ix_supplier_documents_supplier_id', 'supplier_documents', ['supplier_id'])

    # One supplier per name already typed on products and orders (same name, any case: once)
    conn = op.get_bind()
    names = {}
    for sql in ("SELECT DISTINCT supplier FROM products WHERE supplier IS NOT NULL",
                "SELECT DISTINCT supplier FROM purchase_orders WHERE supplier IS NOT NULL"):
        for (n,) in conn.execute(sa.text(sql)):
            n = (n or "").strip()
            if n and n.lower() not in names:
                names[n.lower()] = n
    now = datetime.utcnow()
    tbl = sa.table('suppliers', sa.column('name', sa.String), sa.column('created_at', sa.DateTime),
                   sa.column('updated_at', sa.DateTime))
    if names:
        op.bulk_insert(tbl, [{"name": n[:255], "created_at": now, "updated_at": now} for n in sorted(names.values())])


def downgrade():
    op.drop_index('ix_supplier_documents_supplier_id', table_name='supplier_documents')
    op.drop_index('ix_supplier_documents_id', table_name='supplier_documents')
    op.drop_table('supplier_documents')
    op.drop_index('ix_suppliers_name', table_name='suppliers')
    op.drop_index('ix_suppliers_id', table_name='suppliers')
    op.drop_table('suppliers')
