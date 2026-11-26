"""Licensed-installer online validation: audit log and revocation list

Revision ID: e1f2a3b4c5d6
Revises: ab12cd34ef56
Create Date: 2026-11-26
"""
from alembic import op
import sqlalchemy as sa

revision = 'e1f2a3b4c5d6'
down_revision = 'ab12cd34ef56'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'license_validation_logs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('client_ip', sa.String(45), nullable=True),
        sa.Column('decision', sa.String(3), nullable=False),
        sa.Column('reason_code', sa.String(40), nullable=True),
        sa.Column('license_format', sa.Integer(), nullable=True),
        sa.Column('license_type', sa.String(20), nullable=True),
        sa.Column('license_hostname', sa.String(255), nullable=True),
        sa.Column('license_mac', sa.String(64), nullable=True),
        sa.Column('machine_hostname', sa.String(255), nullable=True),
        sa.Column('license_sha256', sa.String(64), nullable=True),
        sa.Column('signature', sa.String(128), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_license_validation_logs_created_at', 'license_validation_logs', ['created_at'])
    op.create_index('ix_license_validation_logs_signature', 'license_validation_logs', ['signature'])

    op.create_table(
        'revoked_licenses',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('signature', sa.String(128), nullable=False),
        sa.Column('hostname', sa.String(255), nullable=True),
        sa.Column('mac', sa.String(64), nullable=True),
        sa.Column('note', sa.String(500), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('signature', name='uq_revoked_licenses_signature'),
    )


def downgrade():
    op.drop_table('revoked_licenses')
    op.drop_index('ix_license_validation_logs_signature', 'license_validation_logs')
    op.drop_index('ix_license_validation_logs_created_at', 'license_validation_logs')
    op.drop_table('license_validation_logs')
