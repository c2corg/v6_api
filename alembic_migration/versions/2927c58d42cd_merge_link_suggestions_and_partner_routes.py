"""Merge link suggestions and partner routes.

The link suggestions (5cc2d6c72b24) and the partner routes (a6e2c4b8d1f7)
both follow b3f0c6a2d7e1: this joins the two heads, nothing else.

Revision ID: 2927c58d42cd
Revises: 5cc2d6c72b24, a6e2c4b8d1f7
Create Date: 2026-12-15 20:45:00.000000

"""

# revision identifiers, used by Alembic.
revision = '2927c58d42cd'
down_revision = ('5cc2d6c72b24', 'a6e2c4b8d1f7')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
