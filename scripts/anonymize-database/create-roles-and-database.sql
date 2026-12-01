-- The roles which own objects in the production database: the restore gives them their objects back,
-- so that the anonymized dump has the same owners and grants as production. No login: this server
-- only lives for the time of the anonymization.
create role "www-data" nologin;
create role "tracking" nologin;
create role "sympa" nologin;

-- Created like the production database, from the template with the PostGIS extensions
create database c2corg template template_postgis owner "www-data" encoding 'UTF8';
