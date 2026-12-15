"""PM check "DB backup" is judged by the Checkmk service "RMAN backup"

Revision ID: c5d6e7f9a0b1
Revises: b4c5d6e7f9a0
Create Date: 2026-12-15
"""
from alembic import op

revision = 'c5d6e7f9a0b1'
down_revision = 'b4c5d6e7f9a0'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("UPDATE pm_checks SET checkmk_services = '^RMAN backup$' "
               "WHERE name = 'DB backup' AND checkmk_services IS NULL")


def downgrade():
    op.execute("UPDATE pm_checks SET checkmk_services = NULL "
               "WHERE name = 'DB backup' AND checkmk_services = '^RMAN backup$'")
