"""Rename the avalanche region FR-68 to Luchonnais.

EAWS names it "Louchonnais". The harvester now replaces that name
(region_polygons.NAME_OVERRIDES); this corrects what is stored, as an unchanged
names file is not stored again.

Revision ID: b7e1f4a8c3d2
Revises: a4d9c2e7f5b1
Create Date: 2026-12-28 10:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'b7e1f4a8c3d2'
down_revision = 'a4d9c2e7f5b1'
branch_labels = None
depends_on = None


def upgrade():
    # each language there is; `updated_at` changes what the caches are keyed on
    op.execute(
        """
        UPDATE guidebook.avalanche_regions
        SET names = (
                SELECT jsonb_object_agg(key, 'Luchonnais') FROM jsonb_each(names)
            ),
            updated_at = clock_timestamp()
        WHERE region_id = 'FR-68' AND names IS NOT NULL AND names != '{}'
        """
    )
    op.execute(
        """
        UPDATE guidebook.harvest_sources
        SET state = jsonb_set(state, '{names,FR-68}', '"Luchonnais"')
        WHERE harvester = 'avalanche.regions' AND state -> 'names' ? 'FR-68'
        """
    )


def downgrade():
    # nothing to restore: the next harvest of a changed names file says it again
    pass
