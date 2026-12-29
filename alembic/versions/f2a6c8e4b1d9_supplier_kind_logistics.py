"""suppliers: kind (goods / logistics). Cargo, shipping, courier and forwarder companies are
logistics and are listed on the Shipments page. Marks the ones already there by name, and adds
one per forwarder name already typed on shipments and orders.

Revision ID: f2a6c8e4b1d9
Revises: e5c1a9d7b3f4
"""
from datetime import datetime
import re

from alembic import op
import sqlalchemy as sa

revision = 'f2a6c8e4b1d9'
down_revision = 'e5c1a9d7b3f4'
branch_labels = None
depends_on = None

# kept in step with app/routers/suppliers.py LOGISTICS_WORDS
WORDS = re.compile(r"cargo|shipping|logistic|courier|freight|forwarder|forwarding|clearing|maritime|\bdhl\b|aramex|fedex|\bups\b|porter|movers", re.I)


def upgrade():
    op.add_column('suppliers', sa.Column('kind', sa.String(length=20), nullable=True))
    conn = op.get_bind()
    have = {}
    for sid, name in conn.execute(sa.text("SELECT id, name FROM suppliers")):
        have[(name or "").strip().lower()] = sid
        if WORDS.search(name or ""):
            conn.execute(sa.text("UPDATE suppliers SET kind = 'logistics' WHERE id = :i"), {"i": sid})
    names = {}
    for sql in ("SELECT DISTINCT forwarder FROM shipments WHERE forwarder IS NOT NULL",
                "SELECT DISTINCT forwarder FROM purchase_orders WHERE forwarder IS NOT NULL"):
        for (n,) in conn.execute(sa.text(sql)):
            n = (n or "").strip()
            if not n:
                continue
            if n.lower() in have:  # already a supplier: it's the forwarder
                conn.execute(sa.text("UPDATE suppliers SET kind = 'logistics' WHERE id = :i"), {"i": have[n.lower()]})
            elif n.lower() not in names:
                names[n.lower()] = n
    now = datetime.utcnow()
    tbl = sa.table('suppliers', sa.column('name', sa.String), sa.column('kind', sa.String),
                   sa.column('created_at', sa.DateTime), sa.column('updated_at', sa.DateTime))
    if names:
        op.bulk_insert(tbl, [{"name": n[:255], "kind": "logistics", "created_at": now, "updated_at": now}
                             for n in sorted(names.values())])


def downgrade():
    op.drop_column('suppliers', 'kind')
