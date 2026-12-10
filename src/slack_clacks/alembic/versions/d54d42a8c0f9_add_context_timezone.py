"""Add the optional scheduling timezone to contexts.

Revision ID: d54d42a8c0f9
Revises: a1b2c3d4e5f6
"""

import sqlalchemy as sa
from alembic import op

revision = "d54d42a8c0f9"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("contexts", sa.Column("timezone", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("contexts", "timezone")
