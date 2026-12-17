"""The migrations must produce the schema the models describe, and the database must enforce it.

The suite already runs the migrations (`upgrade_sync` in conftest), so a migration that cannot be
applied was caught. What nothing checked is whether the schema the migrations build is the schema
the code describes. It was not: `alembic check` on main reported a missing unique rule on supplier
credit-note numbers, five unique indexes the models had stopped declaring, a column the models did
not know about and a set of index renames. CI ran `alembic check` and had been failing on it.

These tests run the same command CI runs, on a database of their own, so the drift cannot come back
without a red test.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]


def _run_alembic(url: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run one alembic command against `url`, in an environment this test states in full.

    This test has been reported as failing inside the suite and passing on its own, and that is still
    OPEN: the report has not been reproduced in the prepared shape alone, in either half of the suite,
    in the full suite, or on the SQLite fallback, and the reviewer tested the inheritance theory below
    directly - `alembic check` with the whole inherited prepared-shape environment returns rc=0,
    identical to the explicit one, and nothing in config, the models or `migrations/env.py` reads those
    variables. So the explicit environment here is hygiene, not a diagnosis: it removes one way a run
    inside the suite could differ from a run outside it, and nothing more.

    Two mechanisms survive and neither is confirmed without the original traceback:
      * `subprocess.run(..., timeout=180)` raising TimeoutExpired under a loaded full-suite run, which
        would arrive as an error rather than an assertion;
      * test ordering, where an earlier module leaves state behind that this subprocess inherits -
        a file in the working directory, or an environment variable set outside `os.environ`'s
        usual lifecycle. The explicit environment closes the second only if the variable is one this
        dict omits; it cannot see a file.
    """
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "DATABASE_URL": url,
        "APP_ENV": "test",
        "ALLOW_SQLITE_FALLBACK": "true",
        "SECRET_KEY": "test-secret-key-not-for-production-0123456789abcdef",
    }
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


@pytest.fixture(scope="module")
def migrated_database(tmp_path_factory: pytest.TempPathFactory) -> str:
    path = tmp_path_factory.mktemp("migrations") / "migrated.db"
    url = f"sqlite+aiosqlite:///{path}"
    result = _run_alembic(url, "upgrade", "head")
    assert result.returncode == 0, f"alembic upgrade head failed:\n{result.stderr[-4000:]}"
    return str(path)


def test_migrations_produce_the_schema_the_models_describe(migrated_database: str) -> None:
    result = _run_alembic(f"sqlite+aiosqlite:///{migrated_database}", "check")
    assert result.returncode == 0, (
        "the migrated schema and the ORM models disagree; autogenerate would now propose changes "
        f"that nobody reviewed:\n{result.stdout[-4000:]}{result.stderr[-2000:]}"
    )


def _duplicate_insert_error(path: str, statement: str, rows: list[tuple[str, ...]]) -> str | None:
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(statement, rows[0])
        try:
            conn.execute(statement, rows[1])
        except sqlite3.IntegrityError as exc:
            return str(exc)
        finally:
            conn.rollback()
    return None


def test_credit_note_number_is_unique_per_tenant(migrated_database: str) -> None:
    """The model declares this rule; before 0030 the database did not enforce it."""
    statement = (
        "INSERT INTO supplier_credit_note"
        " (id, tenant_id, invoice_id, number, currency, amount, reason, status, version,"
        "  created_at, updated_at)"
        " VALUES (?, ?, 'inv-1', 'CN-1', 'EGP', 10, '', 'issued', 1,"
        "  '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
    )
    error = _duplicate_insert_error(
        migrated_database, statement, [("cn-a", "tenant-1"), ("cn-b", "tenant-1")]
    )
    assert error is not None, "two credit notes in one tenant were allowed to share a number"

    # The same number in a different tenant stays legal: the rule is per tenant.
    other_tenant = (
        "INSERT INTO supplier_credit_note"
        " (id, tenant_id, invoice_id, number, currency, amount, reason, status, version,"
        "  created_at, updated_at)"
        " VALUES ('cn-c', 'tenant-2', 'inv-2', 'CN-1', 'EGP', 10, '', 'issued', 1,"
        "  '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
    )
    with sqlite3.connect(migrated_database) as conn:
        conn.execute(other_tenant)
        conn.rollback()


def test_supplier_city_ar_is_declared_on_the_model_and_the_table() -> None:
    """app/services/po.py renders the Arabic city with getattr(supplier, "city_ar").

    When the model did not declare the column that getattr always returned None, so Arabic purchase
    orders silently printed the English city.
    """
    from app.db.models.entities import Supplier

    assert "city_ar" in Supplier.__table__.columns, "Supplier no longer declares city_ar"
