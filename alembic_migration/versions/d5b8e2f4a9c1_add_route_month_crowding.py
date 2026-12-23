"""Add the materialized view of the crowding of the routes by month.

The box "When to go" of a route (c2corg/c2c_ui#5765): by month, its outings
and how crowded the outings say it was (frequentation), ranked among the
months of the routes of the same activity. The ranks follow the outings: no
threshold to set. Refreshed every night by a job (jobs/route_crowding.py).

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
# - the level of an outing: quiet 0, some 1, crowded 2, overcrowded 3; the score
#   of a month is the mean of its levels, drawn towards the mean of the route
#   (towards that of the site, for a route without levels) as if it had 5 more
#   outings of that mean: a month of 2 outings does not stand out on its own
# - a month is in season with 5 % of the outings of the route or more
# - its rank: the share of the months in season of the routes of the same
#   activity (the first of the route) that are less crowded, from 0 to 1
# - the rank of the route: the same, for its mean level (drawn towards that of
#   the site), among the routes of its activity with 10 levels or more
SELECT = """
WITH outing_months AS (
  SELECT DISTINCT a.parent_document_id AS route_id, o.document_id AS outing_id,
    extract(month FROM o.date_start)::int AS month,
    o.date_start >= current_date - interval '5 years' AS recent,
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
  SELECT route_id, outings, rated, activity,
    CASE WHEN rated >= 10 THEN percent_rank() OVER (
      PARTITION BY activity, rated >= 10 ORDER BY score
    ) END AS rank
  FROM routes_kept
),
months AS (
  SELECT k.route_id, k.month, count(*) AS outings, count(k.level) AS rated,
    coalesce(sum(k.level), 0) AS points, avg(k.level) AS level
  FROM kept k
  JOIN routes_kept USING (route_id)
  GROUP BY k.route_id, k.month
),
route_levels AS (
  SELECT route_id, avg(level) AS level FROM kept GROUP BY route_id
),
scored AS (
  SELECT m.route_id, m.month, m.outings, m.rated, r.activity,
    m.outings >= 0.05 * r.outings AS in_season,
    (m.points + 5 * coalesce(l.level, site.level)) / (m.rated + 5) AS score
  FROM months m
  JOIN routes_kept r USING (route_id)
  JOIN route_levels l USING (route_id)
  CROSS JOIN site
)
SELECT s.route_id, s.month, s.outings, s.rated, s.in_season,
  CASE WHEN s.in_season THEN percent_rank() OVER (
    PARTITION BY s.activity, s.in_season ORDER BY s.score
  ) END::float AS rank,
  r.outings AS route_outings, r.rated AS route_rated, r.rank::float AS route_rank
FROM scored s
JOIN routes_ranked r USING (route_id)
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
