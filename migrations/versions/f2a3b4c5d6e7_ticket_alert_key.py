"""Checkmk alerts: tickets.alert_key links repeat alerts to one open ticket

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = 'f2a3b4c5d6e7'
down_revision = 'e1f2a3b4c5d6'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('tickets', sa.Column('alert_key', sa.String(255), nullable=True))
    op.create_index('ix_tickets_alert_key', 'tickets', ['alert_key'])


def downgrade():
    op.drop_index('ix_tickets_alert_key', table_name='tickets')
    op.drop_column('tickets', 'alert_key')
