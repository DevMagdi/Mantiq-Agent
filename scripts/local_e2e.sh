#!/bin/bash
# Local full-stack harness: real backend (SQLite, migrated+seeded), real frontend dev server,
# then a Playwright run. Everything lives inside one shell so the processes die with it.
set -u
cd "$(dirname "$0")/.." || exit 1
ROOT=$(pwd)
DB=/tmp/e2e-local.db
export DATABASE_URL="sqlite+aiosqlite:///$DB"
export ALLOW_SQLITE_FALLBACK=true
export SECRET_KEY="local-e2e-secret-key-0123456789abcdef"
export ENCRYPTION_MASTER_KEY="local-e2e-master-key-0123456789abcdef"
export LLM_PROVIDER=fake
export ACCOUNTING_ENABLED=true
export RATE_LIMIT_ENABLED=false
export BOOTSTRAP_ON_START=false
export DEMO_SEED_ON_START=false

SPEC="${1:-e2e/auth.spec.ts}"; shift 2>/dev/null || true

cd "$ROOT/backend" || exit 1
rm -f "$DB"
.venv/bin/alembic upgrade head >/tmp/h-migrate.log 2>&1 || { echo "MIGRATE FAILED"; tail -5 /tmp/h-migrate.log; exit 1; }
.venv/bin/python -m app.cli bootstrap --demo >/tmp/h-bootstrap.log 2>&1 || { echo "BOOTSTRAP FAILED"; tail -5 /tmp/h-bootstrap.log; exit 1; }
.venv/bin/python -m app.cli seed-demo >/tmp/h-seed.log 2>&1 || { echo "SEED FAILED"; tail -5 /tmp/h-seed.log; exit 1; }
# A second tenant, so the cross-tenant spec has somebody to be.
.venv/bin/python -m app.cli create-tenant "E2E Two" e2e-two >/tmp/h-tenant.log 2>&1 || true
.venv/bin/python -m app.cli seed-demo --slug e2e-two >>/tmp/h-tenant.log 2>&1 || true

.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --log-level warning >/tmp/h-api.log 2>&1 &
API=$!
for _ in $(seq 1 40); do curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 && break; sleep 1; done
curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 || { echo "API NEVER HEALTHY"; tail -20 /tmp/h-api.log; kill $API; exit 1; }
echo "api up"

cd "$ROOT/frontend" || { kill $API; exit 1; }
# The built bundle, not the dev server: this is what a deployment ships, and it is faster.
npm run build >/tmp/h-build.log 2>&1 || { echo "BUILD FAILED"; tail -20 /tmp/h-build.log; kill $API; exit 1; }
npx vite preview --port 5173 --strictPort >/tmp/h-vite.log 2>&1 &
VITE=$!
for _ in $(seq 1 40); do curl -fsS http://127.0.0.1:5173/ >/dev/null 2>&1 && break; sleep 1; done
curl -fsS http://127.0.0.1:5173/ >/dev/null 2>&1 || { echo "VITE NEVER UP"; tail -20 /tmp/h-vite.log; kill $API $VITE; exit 1; }
echo "frontend up"

shift; npm run e2e:local -- "$SPEC" --reporter=list "$@" 2>&1 | tail -40
RC=$?
echo "playwright exit: $RC"
kill $API $VITE 2>/dev/null
wait $API $VITE 2>/dev/null
exit $RC
