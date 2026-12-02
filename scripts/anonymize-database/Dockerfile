# Anonymizes a dump of the production database: the dump is restored, the personal data is removed
# (anonymize-data.sql), and an anonymized dump is written, all at the first start of the container
# (docker-entrypoint-initdb.d). Same base image as the production database.
FROM postgis/postgis:18-3.6

# The server of the initialization is stopped with a checkpoint after the restore: on a slow disk it takes
# more than the 60 s which pg_ctl waits by default, and the container then exits.
ENV PGCTLTIMEOUT=600

# They run after the image's own 10_postgis.sh, which creates template_postgis.
COPY create-roles-and-database.sh /docker-entrypoint-initdb.d/20-create-roles-and-database.sh
COPY restore-dump.sh /docker-entrypoint-initdb.d/30-restore-dump.sh
COPY anonymize-data.sql /docker-entrypoint-initdb.d/40-anonymize-data.sql
COPY create-anonymous-dump.sh /docker-entrypoint-initdb.d/50-create-anonymous-dump.sh
# Executable scripts are run, the others would be sourced by the entrypoint
RUN chmod 755 /docker-entrypoint-initdb.d/20-create-roles-and-database.sh /docker-entrypoint-initdb.d/30-restore-dump.sh /docker-entrypoint-initdb.d/50-create-anonymous-dump.sh
