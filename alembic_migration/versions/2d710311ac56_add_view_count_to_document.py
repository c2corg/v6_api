"""Add view count to document.

Revision ID: 2d710311ac56
Revises: 8e1f3a5c7b92
Create Date: 2024-01-08 13:28:50.090334

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '2d710311ac56'
down_revision = '8e1f3a5c7b92'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'documents',
        sa.Column(
            'view_count',
            sa.Integer(),
            nullable=False,
            server_default='0',
        ),
        schema='guidebook',
    )


def downgrade():
    op.drop_column('documents', 'view_count', schema='guidebook')
