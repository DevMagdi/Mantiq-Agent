#!/bin/sh
# Least-privilege application role, plus the narrow role the sign-in lookup needs.
#
# The compose database is created by the image's superuser (`POSTGRES_USER`), which bypasses row-level
# security entirely — that is why the policies in migration 0010 had no effect in a real deployment.
# The API and workers connect as `procureai_login`, which inherits `procureai_app`: DML only, no DDL,
# and subject to every tenant policy.
#
# Sign-in happens before a tenant is known, and `app_user` is invisible without a tenant context, so
# the login lookup runs on `procureai_auth`, a role whose only power is BYPASSRLS. It is used by one
# query (`app/services/auth.py:_lookup_ids`), through `AUTH_DATABASE_URL`.
#
# `procureai_ops` is the human side of the audit trail: it inherits `procureai_operator` (migration
# 0036), which may SELECT the audit rows that belong to no tenant and nothing else. A deployment sets
# `OPERATOR_DATABASE_URL` to it; the application never connects as it.
set -eu

APP_PASSWORD="${APP_DB_PASSWORD:-app-change-me}"
AUTH_PASSWORD="${AUTH_DB_PASSWORD:-auth-change-me}"
OPS_PASSWORD="${OPS_DB_PASSWORD:-ops-change-me}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_app') THEN
    CREATE ROLE procureai_app NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_login') THEN
    CREATE ROLE procureai_login LOGIN PASSWORD '${APP_PASSWORD}';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_auth') THEN
    CREATE ROLE procureai_auth LOGIN PASSWORD '${AUTH_PASSWORD}' BYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_ops') THEN
    CREATE ROLE procureai_ops LOGIN PASSWORD '${OPS_PASSWORD}';
  END IF;
END \$\$;
GRANT procureai_app TO procureai_login;
GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO procureai_login, procureai_auth, procureai_ops;
GRANT USAGE ON SCHEMA public TO procureai_app, procureai_auth, procureai_ops;
-- The table grants for procureai_auth live in migration 0019: the tables do not exist yet at init time.
SQL
echo "procureai: application roles created"
