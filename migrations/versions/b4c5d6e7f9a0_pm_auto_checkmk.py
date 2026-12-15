"""Automatic PM: Checkmk services per PM check; checkups without a person

Revision ID: b4c5d6e7f9a0
Revises: a3b4c5d6e7f9
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = 'b4c5d6e7f9a0'
down_revision = 'a3b4c5d6e7f9'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('pm_checks', sa.Column('checkmk_services', sa.String(200), nullable=True))
    op.alter_column('pm_checkups', 'performed_by', existing_type=sa.Integer(), nullable=True)
    op.execute("UPDATE pm_checks SET checkmk_services = '^Filesystem ' WHERE name = 'Free storage'")
    op.execute("UPDATE pm_checks SET checkmk_services = '^Service (?!Summary$)' WHERE name = 'Services'")


def downgrade():
    op.execute("UPDATE pm_checkups SET performed_by = (SELECT MIN(id) FROM users) WHERE performed_by IS NULL")
    op.alter_column('pm_checkups', 'performed_by', existing_type=sa.Integer(), nullable=False)
    op.drop_column('pm_checks', 'checkmk_services')
