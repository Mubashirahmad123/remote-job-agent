"""Let a user's saved evidence go when their whole account is deleted.

Snapshots stay immutable otherwise: updates are always refused, and a delete
needs ``app.delete_workspace`` set to the row's own workspace in the same
transaction. Row-level security still applies on top.

Revision ID: 0010_account_deletion
Revises: 0009_apply_safety
"""

from alembic import op


revision = "0010_account_deletion"
down_revision = "0009_apply_safety"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """CREATE OR REPLACE FUNCTION reject_user_product_snapshot_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE'
               AND OLD.workspace_id = current_setting('app.delete_workspace', true) THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'user-product snapshots are immutable';
        END;
        $$"""
    )


def downgrade() -> None:
    op.execute(
        """CREATE OR REPLACE FUNCTION reject_user_product_snapshot_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'user-product snapshots are immutable';
        END;
        $$"""
    )
