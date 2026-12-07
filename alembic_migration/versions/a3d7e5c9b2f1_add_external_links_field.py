"""Track the links of the address fields of the documents (the site of a hut...).

The links of the texts are one row per locale and URL. The address field of a
waypoint or a book (`url`) is one row per document and field, with no locale:
a surrogate key, a nullable locale and lang, the field. The rows go with
their document (foreign key, cascade).

Revision ID: a3d7e5c9b2f1
Revises: f8c2a6d4e1b9
Create Date: 2026-12-04 16:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a3d7e5c9b2f1'
down_revision = 'f8c2a6d4e1b9'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint('external_links_pkey', 'external_links', schema='guidebook')
    op.add_column(
        'external_links',
        sa.Column('id', sa.BigInteger(), sa.Identity(), nullable=False),
        schema='guidebook',
    )
    op.create_primary_key(
        'external_links_pkey', 'external_links', ['id'], schema='guidebook'
    )
    op.add_column(
        'external_links',
        sa.Column('field', sa.String(length=20), nullable=True),
        schema='guidebook',
    )
    op.alter_column(
        'external_links', 'document_locale_id', nullable=True, schema='guidebook'
    )
    op.alter_column('external_links', 'lang', nullable=True, schema='guidebook')
    # a link of a text (a locale), or of a field (no locale)
    op.create_check_constraint(
        'external_links_text_or_field',
        'external_links',
        '(document_locale_id IS NULL) = (field IS NOT NULL)',
        schema='guidebook',
    )
    op.create_index(
        'uq_external_links_locale_url',
        'external_links',
        ['document_locale_id', 'url'],
        unique=True,
        schema='guidebook',
        postgresql_where=sa.text('document_locale_id IS NOT NULL'),
    )
    op.create_index(
        'uq_external_links_document_field',
        'external_links',
        ['document_id', 'field'],
        unique=True,
        schema='guidebook',
        postgresql_where=sa.text('field IS NOT NULL'),
    )
    op.create_foreign_key(
        'fk_external_links_document',
        'external_links',
        'documents',
        ['document_id'],
        ['document_id'],
        source_schema='guidebook',
        referent_schema='guidebook',
        ondelete='CASCADE',
    )


def downgrade():
    op.execute('DELETE FROM guidebook.external_links WHERE field IS NOT NULL')
    op.drop_constraint(
        'fk_external_links_document', 'external_links', schema='guidebook'
    )
    op.drop_index(
        'uq_external_links_document_field',
        table_name='external_links',
        schema='guidebook',
    )
    op.drop_index(
        'uq_external_links_locale_url', table_name='external_links', schema='guidebook'
    )
    op.drop_constraint(
        'external_links_text_or_field', 'external_links', schema='guidebook'
    )
    op.alter_column('external_links', 'lang', nullable=False, schema='guidebook')
    op.alter_column(
        'external_links', 'document_locale_id', nullable=False, schema='guidebook'
    )
    op.drop_column('external_links', 'field', schema='guidebook')
    op.drop_constraint('external_links_pkey', 'external_links', schema='guidebook')
    op.drop_column('external_links', 'id', schema='guidebook')
    op.create_primary_key(
        'external_links_pkey',
        'external_links',
        ['document_locale_id', 'url'],
        schema='guidebook',
    )
