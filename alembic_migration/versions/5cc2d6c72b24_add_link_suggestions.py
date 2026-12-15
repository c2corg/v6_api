"""Add the tables of the suggestions of internal links (c2corg_api.linksuggest).

The open suggestions, the decisions on them (kept: the feedback and the
measures of quality), what the job analysed (locale versions, target
signatures), the capitalization rates of the names, the names set aside by the
moderators and the runs of the job. See docs/link-suggestions.md.

Revision ID: 5cc2d6c72b24
Revises: b3f0c6a2d7e1
Create Date: 2026-12-14 23:02:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = '5cc2d6c72b24'
down_revision = 'b3f0c6a2d7e1'
branch_labels = None
depends_on = None

# PostgreSQL 9.6 in production: plain tables, serial ids, no enum.


def upgrade():
    op.create_table(
        'link_suggestion_cap_rates',
        sa.Column('key', sa.String(length=250), nullable=False),
        sa.Column('capitalized', sa.Integer(), nullable=False),
        sa.Column('total', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('key'),
        schema='guidebook',
    )

    op.create_table(
        'link_suggestion_runs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column(
            'started_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column('duration', sa.Float(), nullable=True),
        sa.Column('cpu', sa.Float(), nullable=True),
        sa.Column('locales', sa.Integer(), nullable=True),
        sa.Column('added', sa.Integer(), nullable=True),
        sa.Column('removed', sa.Integer(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        schema='guidebook',
    )

    op.create_index(
        'ix_guidebook_link_suggestion_runs_started_at',
        'link_suggestion_runs',
        ['started_at'],
        unique=False,
        schema='guidebook',
    )

    op.create_table(
        'link_suggestion_locales',
        sa.Column('document_id', sa.Integer(), nullable=False),
        sa.Column('lang', sa.String(length=2), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column(
            'analysed_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ['document_id'], ['guidebook.documents.document_id'], ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('document_id', 'lang'),
        schema='guidebook',
    )

    op.create_table(
        'link_suggestion_targets',
        sa.Column('document_id', sa.Integer(), nullable=False),
        sa.Column('signature', sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ['document_id'], ['guidebook.documents.document_id'], ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('document_id'),
        schema='guidebook',
    )

    op.create_table(
        'link_suggestions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('document_id', sa.Integer(), nullable=False),
        sa.Column('lang', sa.String(length=2), nullable=False),
        sa.Column('locale_version', sa.Integer(), nullable=False),
        sa.Column('action', sa.String(length=10), nullable=False),
        sa.Column('field', sa.String(length=30), nullable=False),
        sa.Column('start_pos', sa.Integer(), nullable=False),
        sa.Column('end_pos', sa.Integer(), nullable=False),
        sa.Column('matched', sa.String(length=250), nullable=False),
        sa.Column('key', sa.String(length=250), nullable=False),
        sa.Column('target_id', sa.Integer(), nullable=False),
        sa.Column('current_target_id', sa.Integer(), nullable=True),
        sa.Column('rule', sa.String(length=30), nullable=False),
        sa.Column('level', sa.String(length=10), nullable=False),
        sa.Column('associated', sa.Boolean(), nullable=False),
        sa.Column('distance_km', sa.Float(), nullable=True),
        sa.Column('capitalized', sa.Boolean(), nullable=False),
        sa.Column(
            'mentions',
            postgresql.JSONB(astext_type=sa.Text()),
            server_default='[]',
            nullable=False,
        ),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ['current_target_id'],
            ['guidebook.documents.document_id'],
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['document_id'], ['guidebook.documents.document_id'], ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['target_id'], ['guidebook.documents.document_id'], ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'document_id',
            'lang',
            'action',
            'target_id',
            name='uq_link_suggestions_locale_action_target',
        ),
        schema='guidebook',
    )

    op.create_index(
        'ix_guidebook_link_suggestions_key',
        'link_suggestions',
        ['key'],
        unique=False,
        schema='guidebook',
    )

    op.create_index(
        'ix_guidebook_link_suggestions_level_document_id',
        'link_suggestions',
        ['level', 'document_id'],
        unique=False,
        schema='guidebook',
    )

    op.create_index(
        'ix_guidebook_link_suggestions_target_id',
        'link_suggestions',
        ['target_id'],
        unique=False,
        schema='guidebook',
    )

    op.create_table(
        'link_suggestion_decisions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('document_id', sa.Integer(), nullable=False),
        sa.Column('lang', sa.String(length=2), nullable=False),
        sa.Column('action', sa.String(length=10), nullable=False),
        sa.Column('target_id', sa.Integer(), nullable=False),
        sa.Column('current_target_id', sa.Integer(), nullable=True),
        sa.Column('key', sa.String(length=250), nullable=False),
        sa.Column('rule', sa.String(length=30), nullable=False),
        sa.Column('level', sa.String(length=10), nullable=False),
        sa.Column('matched', sa.String(length=250), nullable=False),
        sa.Column('excerpt', sa.String(length=300), nullable=True),
        sa.Column('outcome', sa.String(length=30), nullable=False),
        sa.Column('corrected_target_id', sa.Integer(), nullable=True),
        sa.Column('reason', sa.String(length=30), nullable=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column(
            'decided_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column('version_id', sa.Integer(), nullable=True),
        sa.Column('reverted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ['corrected_target_id'],
            ['guidebook.documents.document_id'],
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['current_target_id'],
            ['guidebook.documents.document_id'],
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['document_id'], ['guidebook.documents.document_id'], ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['target_id'], ['guidebook.documents.document_id'], ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(['user_id'], ['users.user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        schema='guidebook',
    )

    op.create_index(
        'ix_guidebook_link_suggestion_decisions_dismissed',
        'link_suggestion_decisions',
        ['document_id', 'lang', 'action', 'target_id'],
        unique=True,
        schema='guidebook',
        postgresql_where=sa.text("outcome = 'dismissed'"),
    )

    op.create_index(
        'ix_guidebook_link_suggestion_decisions_key',
        'link_suggestion_decisions',
        ['key'],
        unique=False,
        schema='guidebook',
    )

    op.create_index(
        'ix_guidebook_link_suggestion_decisions_pair',
        'link_suggestion_decisions',
        ['document_id', 'target_id'],
        unique=False,
        schema='guidebook',
    )

    op.create_index(
        'ix_guidebook_link_suggestion_decisions_rule_decided_at',
        'link_suggestion_decisions',
        ['rule', 'decided_at'],
        unique=False,
        schema='guidebook',
    )

    op.create_table(
        'link_suggestion_key_overrides',
        sa.Column('key', sa.String(length=250), nullable=False),
        sa.Column('action', sa.String(length=10), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column(
            'set_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(['user_id'], ['users.user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('key'),
        schema='guidebook',
    )


def downgrade():
    op.drop_index(
        'ix_guidebook_link_suggestion_decisions_rule_decided_at',
        table_name='link_suggestion_decisions',
        schema='guidebook',
    )
    op.drop_index(
        'ix_guidebook_link_suggestion_decisions_pair',
        table_name='link_suggestion_decisions',
        schema='guidebook',
    )
    op.drop_index(
        'ix_guidebook_link_suggestion_decisions_key',
        table_name='link_suggestion_decisions',
        schema='guidebook',
    )
    op.drop_index(
        'ix_guidebook_link_suggestion_decisions_dismissed',
        table_name='link_suggestion_decisions',
        schema='guidebook',
    )
    op.drop_index(
        'ix_guidebook_link_suggestions_target_id',
        table_name='link_suggestions',
        schema='guidebook',
    )
    op.drop_index(
        'ix_guidebook_link_suggestions_level_document_id',
        table_name='link_suggestions',
        schema='guidebook',
    )
    op.drop_index(
        'ix_guidebook_link_suggestions_key',
        table_name='link_suggestions',
        schema='guidebook',
    )
    op.drop_index(
        'ix_guidebook_link_suggestion_runs_started_at',
        table_name='link_suggestion_runs',
        schema='guidebook',
    )
    op.drop_table('link_suggestion_key_overrides', schema='guidebook')
    op.drop_table('link_suggestion_decisions', schema='guidebook')
    op.drop_table('link_suggestions', schema='guidebook')
    op.drop_table('link_suggestion_targets', schema='guidebook')
    op.drop_table('link_suggestion_locales', schema='guidebook')
    op.drop_table('link_suggestion_runs', schema='guidebook')
    op.drop_table('link_suggestion_cap_rates', schema='guidebook')
