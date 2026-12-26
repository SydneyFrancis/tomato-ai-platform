#!/bin/sh
# Create the service logins and apply the schema. Safe to run again.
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
