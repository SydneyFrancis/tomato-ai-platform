#!/bin/sh
# Create the service logins, apply the schema to an empty database, then every migration that is new.
# Safe to run again. A change of the schema is a new file in migrations/, numbered in order.
# Needs DATABASE_ADMIN_URL, PLATFORM_DB_PASSWORD, AI_DB_PASSWORD, READONLY_DB_PASSWORD and REPLICATOR_PASSWORD.
set -eu
: "${DATABASE_ADMIN_URL:?}" "${PLATFORM_DB_PASSWORD:?}" "${AI_DB_PASSWORD:?}" "${READONLY_DB_PASSWORD:?}" "${REPLICATOR_PASSWORD:?}"
cd "$(dirname "$0")"
run() { psql "$DATABASE_ADMIN_URL" -qAt -v ON_ERROR_STOP=1 "$@"; }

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
SQL

if run -c "SELECT 1 FROM pg_tables WHERE tablename='tenants' AND schemaname='public'" | grep -q 1; then
  echo "schema already applied, skipping"
else
  run --single-transaction -f schema.sql
  echo "schema applied"
fi

run -c "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
for file in migrations/*.sql; do
  name=$(basename "$file" .sql)
  if [ -z "$(run -c "SELECT 1 FROM schema_migrations WHERE name = '$name'")" ]; then
    # In one transaction with its entry, so that a failed migration leaves nothing behind.
    run --single-transaction -f "$file" -c "INSERT INTO schema_migrations (name) VALUES ('$name')"
    echo "migration $name applied"
  fi
done
