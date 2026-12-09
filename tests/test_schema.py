"""Runs schema.sql on a real PostgreSQL server and checks its tables and triggers.

This needs psql and a server where the test may create and drop a throwaway
database. Point the standard libpq variables (PGHOST, PGPORT, PGUSER,
PGPASSWORD) at it and set SKILLSWAP_TEST_POSTGRES=1. Without that the test is
skipped locally, and it fails on CI, where it must always run.
"""
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SQL = Path(__file__).resolve().parent / "sql"


# The checks are plpgsql asserts, which a server setting could turn off
PSQL_OPTIONS = "-c client_min_messages=warning -c plpgsql.check_asserts=on"


def psql(*arguments, database="postgres"):
    environment = {**os.environ, "PGOPTIONS": PSQL_OPTIONS}
    return subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", database, *arguments],
                          env=environment, capture_output=True, text=True, timeout=120, check=False)


def client_is(database, name, condition):
    """Whether the named client is connected to the database and its row in pg_stat_activity meets the condition."""
    result = psql("-tA", "-c", "select count(*) from pg_stat_activity"
                  f" where datname = current_database() and application_name = '{name}' and {condition}",
                  database=database)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip() != "0"


def wait_until(condition, what):
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting until {what}"
        time.sleep(0.05)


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


@pytest.fixture
def session(database):
    """Starts psql as a named client, which runs the SQL written to it as it arrives."""
    clients = []

    def start(name):
        environment = {**os.environ, "PGOPTIONS": PSQL_OPTIONS, "PGAPPNAME": name}
        client = subprocess.Popen(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", database], env=environment,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        clients.append(client)
        return client

    yield start
    for client in clients:
        if client.poll() is None:
            client.kill()
            client.communicate()


def test_schema_sql_on_postgresql(database):
    scripts = [SQL / "supabase_stub.sql", SQL / "before_schema.sql", ROOT / "schema.sql", SQL / "schema_checks.sql"]
    for script in scripts:
        result = psql("-f", str(script), database=database)
        assert result.returncode == 0, f"{script.name} failed:\n{result.stdout}{result.stderr}"


ALICE = "00000000-0000-4000-8000-0000000000a1"
BOB = "00000000-0000-4000-8000-0000000000b2"


def like(swiper, swiped):
    return f"insert into swipes (swiper_id, swiped_id, direction) values ('{swiper}', '{swiped}', 'like');\n"


def test_two_likes_saved_at_the_same_moment_make_a_match(database, session):
    # Each like is saved in its own transaction, and neither can see the other
    # one before it commits. The second like has to wait for the first.
    for script in (SQL / "supabase_stub.sql", ROOT / "schema.sql"):
        result = psql("-f", str(script), database=database)
        assert result.returncode == 0, f"{script.name} failed:\n{result.stdout}{result.stderr}"
    users = psql("-c", f"insert into auth.users (id, email) values ('{ALICE}', 'alice@example.com'), "
                       f"('{BOB}', 'bob@example.com')", database=database)
    assert users.returncode == 0, users.stderr

    first = session("first like")
    first.stdin.write("begin;\n" + like(ALICE, BOB))
    first.stdin.flush()
    # It has a transaction id once the insert has run, not just the begin
    wait_until(lambda: client_is(database, "first like", "state = 'idle in transaction' and backend_xid is not null"),
               "the first like is saved and not yet committed")
    second = session("second like")
    second.stdin.write("begin;\n" + like(BOB, ALICE) + "commit;\n\\q\n")
    second.stdin.flush()
    wait_until(lambda: second.poll() is not None
               or client_is(database, "second like", "state = 'active' and wait_event_type = 'Lock'"),
               "the second like is saved or waits")
    first_output = first.communicate("commit;\n", timeout=30)
    second_output = second.communicate(timeout=30)
    assert first.returncode == 0, first_output
    assert second.returncode == 0, second_output

    matches = psql("-tA", "-c", "select user1_id, user2_id from matches", database=database)
    assert matches.stdout.split() == [f"{ALICE}|{BOB}"]
