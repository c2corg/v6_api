\connect c2corg

-- This file contains SQL queries used to remove personal data before exporting the database to a public dump

-- Replaces a free text by a lorem ipsum of the same length: NULL stays NULL, empty stays empty, and the
-- length distribution is preserved (so that layout edge cases remain testable) without keeping any content.
create function pg_temp.lorem(t text) returns text language sql immutable as $$
  select left(repeat('Lorem ipsum dolor sit amet, consectetur adipiscing elit. ', length(t) / 57 + 1), length(t))
$$;

-- Replaces the emails, the phone numbers and the @mentions of users found in a free text by fake ones.
create function pg_temp.scrub(t text) returns text language sql immutable as $$
  select regexp_replace(regexp_replace(
    regexp_replace(t, '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', 'email@example.com', 'g'),
    '(^|[^A-Za-z0-9._%+-])@[A-Za-z_][A-Za-z0-9_.-]*', '\1@user', 'g'),
    '(\+|\y00)[0-9]{2}[ .-]?(\(0\)|0)?[ .-]?[0-9]{1,3}([ .-]?[0-9]{2,4}){2,4}|\y0[1-9]([ .-]?[0-9]{2}){4}\y', '00 00 00 00 00', 'g')
$$;

-- The unique constraints on username and forum_username are checked row by row: setting them to 'user' || id in
-- one update fails when a real account is already named like another account's new name (e.g. "user1234").
-- Everybody is first renamed with a prefix that no account uses.
do $$
begin
  if exists (select 1 from users.user where lower(username) like 'tmpanon%' or lower(forum_username) like 'tmpanon%') then
    raise exception 'the temporary prefix tmpanon is already used by an account';
  end if;
end $$;
update users.user set username = 'tmpanon' || id, forum_username = 'tmpanon' || id;

-- Replace users'data by fake data. The name is the one displayed to everybody (history of the documents, authors
-- of the outings...): it is kept for the users whose profile is public if it is a single word (a pseudonym), and replaced
-- by `User <id>` for everybody else (a name with several words, an email...). The `is_profile_public` flag is kept.
-- password = c2c
update users.user set username = 'user' || id, forum_username = 'user' || id, email = 'user' || id || '@example.com', email_validated = true, email_to_validate = null, moderator = false, validation_nonce = null, validation_nonce_expire = null, password = '$2b$12$JPOxvA1AUc4LRUE6OJMlLeFoKoTYjfGpnBsC4tSE7VhAh3e/AmeGi', last_modified = now(), lang = 'en', feed_filter_activities = '{}', feed_followed_only = false,  blocked = false, feed_filter_langs = '{}', name = case when is_profile_public and name ~ '^[^[:space:]@]+$' then name else 'User ' || id end, tos_validated = now(), ratelimit_remaining = null, ratelimit_reset = null, ratelimit_last_blocked_window = null, ratelimit_times = 0;

-- What the UI keeps for each user on all their devices (closed banners...): cleared. A dump made before the
-- migration 2026-12 has no such column.
do $$
begin
  if exists (select 1 from information_schema.columns where table_schema = 'users' and table_name = 'user' and column_name = 'ui_preferences') then
    update users.user set ui_preferences = '{}';
  end if;
end $$;

-- Only the documents, their history, their users and the reference data are exported. All the other tables are
-- emptied: subscriptions, bookmarks and tokens of the users, tracking data, moderation tools (account removals,
-- deleted and merged documents, link suggestions and checks...), state and results of the jobs (harvested data...).
-- It is a list of what is KEPT, so that a new table is never exported by mistake: add a table here only if
-- developers need its rows, and if no personal data is left in them (anonymize them below otherwise).
-- All in one statement: it fails if a table which is kept references one which is not.
do $$
declare
  kept constant text[] := array[
    'users.user',
    -- the documents and their history
    'guidebook.documents', 'guidebook.documents_archives', 'guidebook.documents_versions', 'guidebook.history_metadata',
    'guidebook.documents_locales', 'guidebook.documents_locales_archives',
    'guidebook.documents_geometries', 'guidebook.documents_geometries_archives',
    'guidebook.areas', 'guidebook.areas_archives', 'guidebook.articles', 'guidebook.articles_archives',
    'guidebook.books', 'guidebook.books_archives', 'guidebook.images', 'guidebook.images_archives',
    'guidebook.maps', 'guidebook.maps_archives', 'guidebook.user_profiles', 'guidebook.user_profiles_archives',
    'guidebook.outings', 'guidebook.outings_archives', 'guidebook.outings_locales', 'guidebook.outings_locales_archives',
    'guidebook.routes', 'guidebook.routes_archives', 'guidebook.routes_locales', 'guidebook.routes_locales_archives',
    'guidebook.waypoints', 'guidebook.waypoints_archives', 'guidebook.waypoints_locales', 'guidebook.waypoints_locales_archives',
    'guidebook.xreports', 'guidebook.xreports_archives', 'guidebook.xreports_locales', 'guidebook.xreports_locales_archives',
    -- what links them, and the homepage feed
    'guidebook.associations', 'guidebook.association_log', 'guidebook.area_associations', 'guidebook.map_associations',
    'guidebook.documents_topics', 'guidebook.cache_versions', 'guidebook.feed_document_changes',
    -- reference data (`coverages`: before the migration which made it `navitia_coverages`)
    'guidebook.langs', 'guidebook.stopareas', 'guidebook.waypoints_stopareas', 'guidebook.navitia_coverages', 'guidebook.coverages',
    -- the migrations already applied
    'tracking.migrations', 'tracking.migrations_lock'
  ];
  emptied text;
begin
  -- the other schemas: PostgreSQL, PostGIS, alembic, and the working tables of dev-database/build.sh
  select string_agg(format('%I.%I', schemaname, tablename), ', ' order by schemaname, tablename) into emptied
  from pg_tables
  where schemaname !~ '^pg_'
    and schemaname not in ('information_schema', 'public', 'tiger', 'tiger_data', 'topology', 'alembic', 'devdb')
    and schemaname || '.' || tablename <> all (kept);
  raise notice 'emptied: %', emptied;
  execute 'truncate ' || emptied;
end $$;

-- State of the synchronization with Elasticsearch: nothing indexed yet
insert into guidebook.es_sync_status VALUES (to_timestamp(0), 1);

-- the partner SSO tables, dropped by the migration 2026-12 (a dump made before it has them)
drop table if exists users.sso_external_id, users.sso_key;

-- the mailing list subscriptions (Sympa), dropped by the migration 2026-12 (a dump made before it has them)
drop schema if exists sympa cascade;

-- Remove personal data in xreports
update guidebook.xreports set author_status = null, activity_rate = null, age = null, gender = null, previous_injuries = null, autonomy = null, supervision = null, qualification = null;
update guidebook.xreports_archives set author_status = null, activity_rate = null, age = null, gender = null, previous_injuries = null, autonomy = null, supervision = null, qualification = null;

-- Replace the free text of xreports (accident narratives, which may name people) by lorem ipsum
update guidebook.xreports_locales set place = pg_temp.lorem(place), route_study = pg_temp.lorem(route_study), conditions = pg_temp.lorem(conditions), training = pg_temp.lorem(training), motivations = pg_temp.lorem(motivations), group_management = pg_temp.lorem(group_management), risk = pg_temp.lorem(risk), time_management = pg_temp.lorem(time_management), safety = pg_temp.lorem(safety), reduce_impact = pg_temp.lorem(reduce_impact), increase_impact = pg_temp.lorem(increase_impact), modifications = pg_temp.lorem(modifications), other_comments = pg_temp.lorem(other_comments);
update guidebook.xreports_locales_archives set place = pg_temp.lorem(place), route_study = pg_temp.lorem(route_study), conditions = pg_temp.lorem(conditions), training = pg_temp.lorem(training), motivations = pg_temp.lorem(motivations), group_management = pg_temp.lorem(group_management), risk = pg_temp.lorem(risk), time_management = pg_temp.lorem(time_management), safety = pg_temp.lorem(safety), reduce_impact = pg_temp.lorem(reduce_impact), increase_impact = pg_temp.lorem(increase_impact), modifications = pg_temp.lorem(modifications), other_comments = pg_temp.lorem(other_comments);
update guidebook.documents_locales set summary = pg_temp.lorem(summary), description = pg_temp.lorem(description) where type = 'x';
update guidebook.documents_locales_archives set summary = pg_temp.lorem(summary), description = pg_temp.lorem(description) where type = 'x';

-- Replace the list of participants of outings (free text, usually real names) by lorem ipsum
update guidebook.outings_locales set participants = pg_temp.lorem(participants);
update guidebook.outings_locales_archives set participants = pg_temp.lorem(participants);

-- Remove personal data in profiles
update guidebook.user_profiles set activities = null, categories = null;
update guidebook.documents_locales set summary = null, description = null where document_id in (select document_id from guidebook.user_profiles);
update guidebook.documents_geometries set geom = null, geom_detail = null where document_id in (select document_id from guidebook.user_profiles);

-- Remove archived profiles as well
update guidebook.user_profiles_archives set activities = null, categories = null;
update guidebook.documents_locales_archives set summary = null, description = null where document_id in (select distinct d.document_id from guidebook.user_profiles_archives p join guidebook.documents_archives d using (id));
update guidebook.documents_geometries_archives set geom = null, geom_detail = null where document_id in (select distinct d.document_id from guidebook.user_profiles_archives p join guidebook.documents_archives d using (id));

-- Replace the texts of the versions masked by the moderators (which only they can read) by lorem ipsum, unless a
-- version which is not masked has the same texts
create temp table masked_locales as
  select document_locales_archive_id as id from guidebook.documents_versions
  group by 1 having bool_and(masked);
do $$
declare
  t text;
  c text;
begin
  for t, c in
    select table_name, column_name
    from information_schema.columns
    where table_schema = 'guidebook' and table_name ~ '_locales_archives$'
      and data_type in ('text', 'character varying') and column_name not in ('lang', 'type')
  loop
    execute format('update guidebook.%1$I set %2$I = pg_temp.lorem(%2$I) where id in (select id from masked_locales) and %2$I <> ''''', t, c);
  end loop;
end $$;

-- Pseudonymize the author of the images (free text, usually a real name)
create temp table image_authors as
  select author, row_number() over (order by author) as n
  from (select author from guidebook.images where author <> ''
        union select author from guidebook.images_archives where author <> '') a;
update guidebook.images i set author = 'Author ' || a.n from image_authors a where i.author = a.author;
update guidebook.images_archives i set author = 'Author ' || a.n from image_authors a where i.author = a.author;

-- Replace the phone numbers of the custodians (people) of huts, campsites... by a fake one
update guidebook.waypoints set phone = '00 00 00 00 00' where phone <> '';
update guidebook.waypoints set phone_custodian = '00 00 00 00 00' where phone_custodian <> '';
update guidebook.waypoints_archives set phone = '00 00 00 00 00' where phone <> '';
update guidebook.waypoints_archives set phone_custodian = '00 00 00 00 00' where phone_custodian <> '';

-- Remove the emails, the phone numbers and the @mentions which people wrote in the free texts. A replacement can be
-- longer than what it replaces (a short email), so the result is cut to the length of the column.
create function pg_temp.scrub_column(t text, c text) returns void language plpgsql as $$
declare
  maxlen integer;
begin
  select character_maximum_length into maxlen
  from information_schema.columns
  where table_schema || '.' || table_name = t and column_name = c;
  execute format(
    'update %1$s set %2$I = left(pg_temp.scrub(%2$I), %3$s) where %2$I is distinct from left(pg_temp.scrub(%2$I), %3$s)',
    t, c, coalesce(maxlen, 1000000000));
end
$$;

select count(pg_temp.scrub_column(tbl || suffix, col))
from (values
  ('guidebook.documents_locales', 'title'), ('guidebook.documents_locales', 'summary'), ('guidebook.documents_locales', 'description'),
  ('guidebook.waypoints_locales', 'access'), ('guidebook.waypoints_locales', 'access_period'), ('guidebook.waypoints_locales', 'external_resources'),
  ('guidebook.routes_locales', 'slope'), ('guidebook.routes_locales', 'remarks'), ('guidebook.routes_locales', 'gear'),
  ('guidebook.routes_locales', 'external_resources'), ('guidebook.routes_locales', 'route_history'),
  ('guidebook.routes_locales', 'slackline_anchor1'), ('guidebook.routes_locales', 'slackline_anchor2'),
  ('guidebook.outings_locales', 'access_comment'), ('guidebook.outings_locales', 'weather'), ('guidebook.outings_locales', 'timing'),
  ('guidebook.outings_locales', 'conditions_levels'), ('guidebook.outings_locales', 'conditions'), ('guidebook.outings_locales', 'avalanches'),
  ('guidebook.outings_locales', 'hut_comment'), ('guidebook.outings_locales', 'route_description')
) as v(tbl, col)
cross join (values (''), ('_archives')) as s(suffix);
select pg_temp.scrub_column('guidebook.history_metadata', 'comment');
