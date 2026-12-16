"""shipments: freight, customs and clearance shared by several supplier orders

Revision ID: e4b8d2f6a1c3
Revises: d5f1b3c7e9a4
Create Date: 2026-12-16 17:10:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e4b8d2f6a1c3'
down_revision = 'd5f1b3c7e9a4'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'shipments',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('shipment_number', sa.String(length=32), nullable=False),
        sa.Column('forwarder', sa.String(length=255)),
        sa.Column('tracking_no', sa.String(length=120)),
        sa.Column('freight_ref', sa.String(length=120)),
        sa.Column('dispatch_date', sa.DateTime()),
        sa.Column('expected_date', sa.DateTime()),
        sa.Column('arrived_date', sa.DateTime()),
        sa.Column('cleared_date', sa.DateTime()),
        sa.Column('customs_ref', sa.String(length=120)),
        sa.Column('freight_cost', sa.Float()),
        sa.Column('customs_cost', sa.Float()),
        sa.Column('duty_pct', sa.Float(), nullable=False, server_default='5'),
        sa.Column('clearance_cost', sa.Float()),
        sa.Column('split_by', sa.String(length=10), nullable=False, server_default='value'),
        sa.Column('other_value', sa.Float()),
        sa.Column('other_weight', sa.Float()),
        sa.Column('other_note', sa.String(length=255)),
        sa.Column('notes', sa.Text()),
        sa.Column('created_at', sa.DateTime()),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_shipments_id', 'shipments', ['id'])
    op.create_index('ix_shipments_shipment_number', 'shipments', ['shipment_number'], unique=True)
    op.add_column('purchase_orders', sa.Column('exchange_rate', sa.Float(), nullable=True))
    op.add_column('purchase_orders', sa.Column('ship_weight', sa.Float(), nullable=True))
    op.add_column('purchase_orders', sa.Column('shipment_id', sa.Integer(), nullable=True))
    op.create_index('ix_purchase_orders_shipment_id', 'purchase_orders', ['shipment_id'])
    op.create_foreign_key('fk_purchase_orders_shipment', 'purchase_orders', 'shipments',
                          ['shipment_id'], ['id'], ondelete='SET NULL')


def downgrade():
    op.drop_constraint('fk_purchase_orders_shipment', 'purchase_orders', type_='foreignkey')
    op.drop_index('ix_purchase_orders_shipment_id', table_name='purchase_orders')
    op.drop_column('purchase_orders', 'shipment_id')
    op.drop_column('purchase_orders', 'ship_weight')
    op.drop_column('purchase_orders', 'exchange_rate')
    op.drop_index('ix_shipments_shipment_number', table_name='shipments')
    op.drop_index('ix_shipments_id', table_name='shipments')
    op.drop_table('shipments')
