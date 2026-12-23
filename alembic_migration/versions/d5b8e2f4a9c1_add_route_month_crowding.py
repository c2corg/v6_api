"""Add the materialized view of the crowding of the routes by month.

The box "Frequentation" of a route (c2corg/c2c_ui#5765): by month, its
outings and how many of them say it was quiet, a bit busy, crowded or
overcrowded (frequentation), and how crowded the route is, ranked among the
routes of the same activity. The rank follows the outings: no threshold to
set. Refreshed every night by a job (jobs/route_crowding.py).

Revision ID: d5b8e2f4a9c1
Revises: c4e9a2f7b1d3
Create Date: 2026-12-23 12:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'd5b8e2f4a9c1'
down_revision = 'c4e9a2f7b1d3'
branch_labels = None
depends_on = None

VIEW = 'guidebook.route_month_crowding'

# - the outings of the last 5 years, or of the last 10 for a route with fewer
#   than 20 outings in 5 years; a route needs 20 outings to be in the view
# - by month, the outings and those of each level of frequentation
#   (frequentation_<level>: SOME is a reserved word)
# - a month is in season with 5 % of the outings of the route or more
# - the rank of the route: the share of the routes of the same activity (its
#   first) less crowded, from 0 to 1, among those with 10 outings telling it;
#   their level is quiet 0, some 1, crowded 2, overcrowded 3, and the mean of a
#   route is drawn towards that of the site as if it had 5 more outings of that
#   mean: a route of 10 outings does not stand out on its own
SELECT = """
WITH outing_months AS (
  SELECT DISTINCT a.parent_document_id AS route_id, o.document_id AS outing_id,
    extract(month FROM o.date_start)::int AS month,
    o.date_start >= current_date - interval '5 years' AS recent,
    o.frequentation::text AS frequentation,
    CASE o.frequentation
      WHEN 'quiet' THEN 0 WHEN 'some' THEN 1
      WHEN 'crowded' THEN 2 WHEN 'overcrowded' THEN 3
    END AS level
  FROM guidebook.associations a
  JOIN guidebook.outings o ON o.document_id = a.child_document_id
  JOIN guidebook.documents d ON d.document_id = o.document_id
  WHERE a.parent_document_type = 'r' AND a.child_document_type = 'o'
    AND d.redirects_to IS NULL
    AND o.date_start > current_date - interval '10 years'
    AND o.date_start <= current_date
),
windows AS (
  SELECT route_id, count(*) FILTER (WHERE recent) >= 20 AS recent_only
  FROM outing_months
  GROUP BY route_id
),
kept AS (
  SELECT m.*
  FROM outing_months m
  JOIN windows w USING (route_id)
  WHERE m.recent OR NOT w.recent_only
),
site AS (
  SELECT avg(level) AS level FROM kept
),
routes_kept AS (
  SELECT k.route_id, count(*) AS outings, count(k.level) AS rated,
    (coalesce(sum(k.level), 0) + 5 * site.level) / (count(k.level) + 5) AS score,
    r.activities[1] AS activity
  FROM kept k
  JOIN guidebook.routes r ON r.document_id = k.route_id
  CROSS JOIN site
  GROUP BY k.route_id, r.activities[1], site.level
  HAVING count(*) >= 20
),
routes_ranked AS (
  SELECT route_id, outings, rated,
    CASE WHEN rated >= 10 THEN percent_rank() OVER (
      PARTITION BY activity, rated >= 10 ORDER BY score
    ) END AS rank
  FROM routes_kept
)
SELECT k.route_id, k.month, count(*) AS outings,
  count(*) FILTER (WHERE k.frequentation = 'quiet') AS frequentation_quiet,
  count(*) FILTER (WHERE k.frequentation = 'some') AS frequentation_some,
  count(*) FILTER (WHERE k.frequentation = 'crowded') AS frequentation_crowded,
  count(*) FILTER (WHERE k.frequentation = 'overcrowded') AS frequentation_overcrowded,
  count(*) >= 0.05 * r.outings AS in_season,
  r.outings AS route_outings, r.rated AS route_rated, r.rank::float AS route_rank
FROM kept k
JOIN routes_ranked r USING (route_id)
GROUP BY k.route_id, k.month, r.outings, r.rated, r.rank
"""


def upgrade():
    op.execute(f'CREATE MATERIALIZED VIEW {VIEW} AS {SELECT}')
    # unique: refreshed CONCURRENTLY, the API reads it meanwhile
    op.execute(
        f'CREATE UNIQUE INDEX ix_route_month_crowding_route_id_month '
        f'ON {VIEW} (route_id, month)'
    )


def downgrade():
    op.execute(f'DROP MATERIALIZED VIEW IF EXISTS {VIEW}')
