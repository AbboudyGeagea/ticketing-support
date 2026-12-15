"""Monitored servers: hostname + IP -> hospital/product for Checkmk alerts

Creates the empty table only. The data is loaded with
`flask import-monitored-servers` because server IPs do not belong in git.

Revision ID: a3b4c5d6e7f9
Revises: f2a3b4c5d6e7
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = 'a3b4c5d6e7f9'
down_revision = 'f2a3b4c5d6e7'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'monitored_servers',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('hostname', sa.String(200), nullable=False),
        sa.Column('ip', sa.String(64), nullable=False),
        sa.Column('description', sa.String(200), nullable=True),
        sa.Column('hospital_id', sa.Integer(), nullable=True),
        sa.Column('product_id', sa.Integer(), nullable=True),
        sa.Column('rustdesk_id', sa.String(50), nullable=True),
        sa.Column('last_alert_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['hospital_id'], ['hospitals.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('ip', 'hostname', name='uq_monitored_servers_ip_hostname'),
    )


def downgrade():
    op.drop_table('monitored_servers')
