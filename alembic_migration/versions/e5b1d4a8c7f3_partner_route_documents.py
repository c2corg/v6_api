"""Partner routes: the match to the c2c documents

`partner_route_documents` matches a partner route to c2c documents (the route,
the highest summit, the access waypoints).

Revision ID: e5b1d4a8c7f3
Revises: d7a3c9e1f5b2
Create Date: 2026-12-08 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'e5b1d4a8c7f3'
down_revision = 'd7a3c9e1f5b2'
branch_labels = None
depends_on = None

ROLES = ('route', 'summit', 'access')
METHODS = ('manual', 'name', 'geom', 'name_geom')


def _in(column, values):
    return '{} IN ({})'.format(column, ', '.join(f"'{v}'" for v in values))


def upgrade():
    op.create_table(
        'partner_route_documents',
        sa.Column(
            'route_id',
            sa.Integer,
            sa.ForeignKey('guidebook.partner_routes.id', ondelete='CASCADE'),
            primary_key=True,
        ),
        sa.Column('role', sa.String(16), primary_key=True),
        sa.Column(
            'document_id',
            sa.Integer,
            sa.ForeignKey('guidebook.documents.document_id', ondelete='CASCADE'),
            primary_key=True,
        ),
        sa.Column('method', sa.String(16), nullable=False),
        sa.Column('score', sa.REAL),
        sa.Column(
            'matched_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            _in('role', ROLES), name='partner_route_documents_role_check'
        ),
        sa.CheckConstraint(
            _in('method', METHODS), name='partner_route_documents_method_check'
        ),
        schema='guidebook',
    )
    # one route and one summit per partner route
    for role in ('route', 'summit'):
        op.create_index(
            f'partner_route_documents_one_{role}_idx',
            'partner_route_documents',
            ['route_id'],
            unique=True,
            postgresql_where=sa.text(f"role = '{role}'"),
            schema='guidebook',
        )
    op.create_index(
        'partner_route_documents_document_id_idx',
        'partner_route_documents',
        ['document_id'],
        schema='guidebook',
    )


def downgrade():
    op.drop_table('partner_route_documents', schema='guidebook')
