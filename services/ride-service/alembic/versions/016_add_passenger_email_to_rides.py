"""Add passenger_email to rides.

The email of the person travelling. When set, ride emails and the payment
receipt go there instead of to the account that made the booking.

Revision ID: 016
Revises: 015
"""
from alembic import op
import sqlalchemy as sa

revision = "016"
down_revision = "015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "rides",
        sa.Column("passenger_email", sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("rides", "passenger_email")
