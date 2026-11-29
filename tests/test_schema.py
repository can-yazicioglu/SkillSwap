"""Runs schema.sql on a real PostgreSQL server and checks its tables and triggers.

This needs psql and a server where the test may create and drop a throwaway
database. Point the standard libpq variables (PGHOST, PGPORT, PGUSER,
PGPASSWORD) at it and set SKILLSWAP_TEST_POSTGRES=1. Without that the test is
skipped locally, and it fails on CI, where it must always run.
"""
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SQL = Path(__file__).resolve().parent / "sql"


def psql(*arguments, database="postgres"):
    # The checks are plpgsql asserts, which a server setting could turn off
    environment = {**os.environ, "PGOPTIONS": "-c client_min_messages=warning -c plpgsql.check_asserts=on"}
    return subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", database, *arguments],
                          env=environment, capture_output=True, text=True, timeout=120, check=False)


@pytest.fixture
def database():
    if os.environ.get("SKILLSWAP_TEST_POSTGRES") != "1":
        if os.environ.get("CI"):
            pytest.fail("CI must run the PostgreSQL schema checks: set SKILLSWAP_TEST_POSTGRES=1")
        pytest.skip("set SKILLSWAP_TEST_POSTGRES=1 and the PG* variables to check schema.sql on PostgreSQL")
    if shutil.which("psql") is None:
        pytest.fail("SKILLSWAP_TEST_POSTGRES=1 is set but psql is not installed")
    name = f"skillswap_test_{uuid.uuid4().hex[:12]}"
    created = psql("-c", f"create database {name}")
    assert created.returncode == 0, created.stderr
    yield name
    psql("-c", f"drop database if exists {name} with (force)")


def test_schema_sql_on_postgresql(database):
    scripts = [SQL / "supabase_stub.sql", SQL / "before_schema.sql", ROOT / "schema.sql", SQL / "schema_checks.sql"]
    for script in scripts:
        result = psql("-f", str(script), database=database)
        assert result.returncode == 0, f"{script.name} failed:\n{result.stdout}{result.stderr}"
