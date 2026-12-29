"""products: retail / residential / both (lighting). Filled from the quotations each product
was quoted on (the quotation's category, else its project's); left empty when never quoted.

Revision ID: d6f0b4a8c2e9
Revises: c4e8a2f6b0d1
"""
from alembic import op
import sqlalchemy as sa

revision = 'd6f0b4a8c2e9'
down_revision = 'c4e8a2f6b0d1'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('products', sa.Column('segment', sa.String(length=20), nullable=True))
    conn = op.get_bind()
    used = {}
    rows = conn.execute(sa.text(
        "SELECT qi.product_id, COALESCE(q.category, pr.category) FROM quotation_items qi "
        "JOIN quotations q ON q.id = qi.quotation_id LEFT JOIN projects pr ON pr.id = q.project_id "
        "WHERE qi.product_id IS NOT NULL"))
    for pid, cat in rows:
        if cat in ("retail", "residential"):
            used.setdefault(pid, set()).add(cat)
    for pid, cats in used.items():
        seg = "both" if len(cats) > 1 else next(iter(cats))
        conn.execute(sa.text("UPDATE products SET segment = :s WHERE id = :i"), {"s": seg, "i": pid})


def downgrade():
    op.drop_column('products', 'segment')
