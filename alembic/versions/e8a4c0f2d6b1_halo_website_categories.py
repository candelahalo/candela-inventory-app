"""product categories as on halolights.uk: Semi Recessed Light -> Semi Recessed,
48V Track Light -> Low Voltage Track, Strip Light -> LED Flex

Revision ID: e8a4c0f2d6b1
Revises: d6f0b4a8c2e9
"""
from alembic import op
import sqlalchemy as sa

revision = 'e8a4c0f2d6b1'
down_revision = 'd6f0b4a8c2e9'
branch_labels = None
depends_on = None

RENAME = [("Semi Recessed Light", "Semi Recessed"), ("48V Track Light", "Low Voltage Track"), ("Strip Light", "LED Flex")]


def upgrade():
    conn = op.get_bind()
    for old, new in RENAME:
        conn.execute(sa.text("UPDATE products SET category = :n WHERE category = :o"), {"n": new, "o": old})


def downgrade():
    conn = op.get_bind()
    for old, new in RENAME:
        conn.execute(sa.text("UPDATE products SET category = :o WHERE category = :n"), {"n": new, "o": old})
