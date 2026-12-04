"""Drop the tables of the partner SSO (/sso_sync, /sso_login), removed.

Revision ID: e4b9c2d7a1f6
Revises: c7e1a4f29b3d
Create Date: 2026-12-04 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'e4b9c2d7a1f6'
down_revision = 'c7e1a4f29b3d'
branch_labels = None
depends_on = None


def upgrade():
    # the partner login of the SNGM (pro-montagne.net), last used in 2018: the
    # accounts it created stay, as any other account. IF EXISTS: the
    # anonymized and preprod dumps made before this migration have the tables
    # dropped already (scripts/anonymize-database), at the previous revision
    op.execute('DROP TABLE IF EXISTS users.sso_external_id')
    op.execute('DROP TABLE IF EXISTS users.sso_key')


def downgrade():
    # the tables come back empty: the links to the partner are not restored
    op.create_table(
        'sso_key',
        sa.Column('domain', sa.String(), nullable=False),
        sa.Column('key', sa.String(), nullable=False),
        sa.PrimaryKeyConstraint('domain'),
        sa.UniqueConstraint('key'),
        schema='users',
    )
    op.create_table(
        'sso_external_id',
        sa.Column('domain', sa.String(), nullable=False),
        sa.Column('external_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('token', sa.String()),
        sa.Column('expire', sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(['domain'], ['users.sso_key.domain']),
        sa.ForeignKeyConstraint(['user_id'], ['users.user.id']),
        sa.PrimaryKeyConstraint('domain', 'external_id'),
        schema='users',
    )
