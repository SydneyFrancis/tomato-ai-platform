#!/bin/sh
# Create the service logins and apply new migrations. Safe to run again.
# Needs DATABASE_ADMIN_URL (the database owner), PLATFORM_DB_PASSWORD and AI_DB_PASSWORD.
set -eu
: "${DATABASE_ADMIN_URL:?}" "${PLATFORM_DB_PASSWORD:?}" "${AI_DB_PASSWORD:?}" "${READONLY_DB_PASSWORD:?}" "${REPLICATOR_PASSWORD:?}"
cd "$(dirname "$0")"
run() { psql "$DATABASE_ADMIN_URL" -qAt -v ON_ERROR_STOP=1 "$@"; }

# psql reads the passwords from its environment, so they never show in a process list.
run <<'SQL'
\getenv platform_password PLATFORM_DB_PASSWORD
\getenv ai_password AI_DB_PASSWORD
\getenv readonly_password READONLY_DB_PASSWORD
\getenv replicator_password REPLICATOR_PASSWORD
SELECT format('CREATE ROLE %I LOGIN', r) FROM unnest(ARRAY['tomato_platform', 'tomato_ai', 'tomato_readonly']) r
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) \gexec
SELECT format('CREATE ROLE %I LOGIN REPLICATION', 'replicator')
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'replicator') \gexec
ALTER ROLE tomato_platform PASSWORD :'platform_password';
ALTER ROLE tomato_ai PASSWORD :'ai_password';
ALTER ROLE tomato_readonly PASSWORD :'readonly_password';
ALTER ROLE replicator PASSWORD :'replicator_password';
SET client_min_messages = warning;
CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now());
SQL

for file in migrations/*.sql; do
  name=$(basename "$file")
  [ -z "$(run -c "SELECT 1 FROM schema_migrations WHERE name = '$name'")" ] || continue
  run --single-transaction -f "$file" -c "INSERT INTO schema_migrations (name) VALUES ('$name')"
  echo "applied $name"
done

# Ensure pg_hba allows streaming replication from the read replica.
HBA=$(run -c "SHOW hba_file")
if ! grep -q "replication.*replicator" "$HBA" 2>/dev/null; then
  echo "host replication replicator all md5" >> "$HBA"
  run -c "SELECT pg_reload_conf()"
  echo "replication pg_hba entry added"
fi
