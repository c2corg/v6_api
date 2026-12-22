"""Drop the Sympa mailing lists: the trigger copying the emails, and the schema.

Revision ID: 8e1f3a5c7b92
Revises: 4f2b8d6e1a93
Create Date: 2026-12-22 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '8e1f3a5c7b92'
down_revision = '4f2b8d6e1a93'
branch_labels = None
depends_on = None


def upgrade():
    # the trigger comes first: it writes to sympa.subscriber_table
    op.execute('DROP TRIGGER IF EXISTS users_email_update ON users.user')
    op.execute('DROP FUNCTION IF EXISTS users.update_mailinglists_email()')
    # the subscriptions are exported before (pg_dump -t sympa.subscriber_table)
    # Unused since 2020: during a rolling deploy only the old /users/mailinglists
    # routes fail, and no client calls them.
    # cd: allow-destructive lists unused since 2020
    op.execute('DROP SCHEMA IF EXISTS sympa CASCADE')


def downgrade():
    # the structures only, empty: the init migration drops them when going down to base
    op.execute('CREATE SCHEMA IF NOT EXISTS sympa')
    op.create_table(
        'subscriber_table',
        sa.Column('list_subscriber', sa.String(length=50), nullable=False),
        sa.Column('user_subscriber', sa.String(length=200), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column(
            'date_subscriber',
            sa.DateTime(),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column('update_subscriber', sa.DateTime(), nullable=True),
        sa.Column('visibility_subscriber', sa.String(length=20), nullable=True),
        sa.Column('reception_subscriber', sa.String(length=20), nullable=True),
        sa.Column('bounce_subscriber', sa.String(length=35), nullable=True),
        sa.Column('bounce_score_subscriber', sa.Integer(), nullable=True),
        sa.Column('comment_subscriber', sa.String(length=150), nullable=True),
        sa.Column('subscribed_subscriber', sa.Integer(), nullable=True),
        sa.Column('included_subscriber', sa.Integer(), nullable=True),
        sa.Column('include_sources_subscriber', sa.String(length=50), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.user.id']),
        sa.PrimaryKeyConstraint('list_subscriber', 'user_subscriber'),
        schema='sympa',
    )
    op.execute("""
CREATE FUNCTION users.update_mailinglists_email()
RETURNS TRIGGER AS
$BODY$
BEGIN
  UPDATE sympa.subscriber_table
  SET user_subscriber = NEW.email
  WHERE user_subscriber = OLD.email;
  RETURN null;
END;
$BODY$
language plpgsql;
""")
    op.execute("""
CREATE TRIGGER users_email_update
AFTER UPDATE ON users.user
FOR EACH ROW
WHEN (OLD.email IS DISTINCT FROM NEW.email)
EXECUTE PROCEDURE users.update_mailinglists_email();
""")
