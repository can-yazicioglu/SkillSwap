"""Runs schema.sql on a real PostgreSQL server and checks its tables and triggers.

This needs psql and a server where the test may create and drop a throwaway
database and add the roles that Supabase has. Point the standard libpq
variables (PGHOST, PGPORT, PGUSER, PGPASSWORD) at it and set
SKILLSWAP_TEST_POSTGRES=1. Without that the test is skipped locally, and it
fails on CI, where it must always run.
"""
import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

import fake_supabase
import test_suggestions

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


def report(reporter, reported):
    return f"insert into reports (reporter_id, reported_id, reason) values ('{reporter}', '{reported}', 'spam');\n"


# A project that was set up with an older schema.sql gets reports by running
# the part of schema.sql from this heading to the end of the file
UPGRADE_HEADING = "Create a match when a like is reciprocated"


def upgrade_part():
    schema = (ROOT / "schema.sql").read_text()
    return schema[schema.index(f"-- {UPGRADE_HEADING}\n"):]


def test_the_readme_and_changelog_name_the_heading_where_the_upgrade_starts():
    assert f"-- {UPGRADE_HEADING}\n" in (ROOT / "schema.sql").read_text()
    for document in ("README.md", "CHANGELOG.md"):
        assert f'from the "{UPGRADE_HEADING}" heading to the end' in (ROOT / document).read_text()


def load_schema_with_alice_and_bob(database, setup="new"):
    """Loads schema.sql and adds two users, Alice and Bob.

    With setup "old" it loads the schema.sql from before reports, whose match
    trigger takes no lock and whose matches keep no last message. With setup
    "upgraded" it does the same, adds the users and then runs the part of
    schema.sql that such a project runs to get reports and the last messages,
    in one piece like the SQL editor does.
    """
    schema = SQL / "old_schema.sql" if setup in ("old", "upgraded") else ROOT / "schema.sql"
    for script in (SQL / "supabase_stub.sql", schema):
        result = psql("-f", str(script), database=database)
        assert result.returncode == 0, f"{script.name} failed:\n{result.stdout}{result.stderr}"
    users = psql("-c", f"insert into auth.users (id, email) values ('{ALICE}', 'alice@example.com'), "
                       f"('{BOB}', 'bob@example.com')", database=database)
    assert users.returncode == 0, users.stderr
    if setup == "upgraded":
        upgraded = psql("-c", upgrade_part(), database=database)
        assert upgraded.returncode == 0, upgraded.stderr


# In PostgreSQL only its owner can use a new table, and since 2026 Supabase by
# default no longer lets its own roles read or write one either. So the API,
# whose secret key has the role service_role, reaches only what schema.sql opens
# to that role.

@pytest.mark.parametrize("setup", ["new", "upgraded"])
def test_every_table_is_open_to_the_secret_key_and_closed_to_the_publishable_key(database, setup):
    load_schema_with_alice_and_bob(database, setup)
    # In a project from before that, only row level security keeps the publishable key out
    tables = psql("-tA", "-c", "select relname from pg_class where relnamespace = 'public'::regnamespace"
                               " and relkind = 'r' and relrowsecurity", database=database).stdout.split()
    assert len(tables) == 7
    rights = psql("-tA", "-F", " ", "-c", """
        select role, relname, privilege
        from pg_class,
             unnest(array['anon', 'authenticated', 'service_role']) as role,
             unnest(array['select', 'insert', 'update', 'delete', 'truncate', 'references', 'trigger']) as privilege
        where relnamespace = 'public'::regnamespace and relkind = 'r'
          and has_table_privilege(role, pg_class.oid, privilege)""", database=database)
    assert rights.returncode == 0, rights.stderr
    assert sorted(rights.stdout.splitlines()) == sorted(
        f"service_role {table} {privilege}"
        for table in tables for privilege in ("select", "insert", "update", "delete"))


@pytest.mark.parametrize("setup", ["new", "upgraded"])
def test_the_secret_key_can_do_what_the_api_does(database, setup):
    load_schema_with_alice_and_bob(database, setup)

    def as_secret_key(sql):
        result = psql("-tA", "-c", "set role service_role", "-c", sql, database=database)
        assert result.returncode == 0, result.stderr
        return result.stdout.split()

    as_secret_key(f"update profiles set bio = 'Hi' where id = '{ALICE}';\n"
                  "insert into skills (name) values ('Guitar');\n"
                  f"insert into user_skills (user_id, skill_id, type) select '{ALICE}', id, 'teach' from skills;\n"
                  + like(ALICE, BOB) + like(BOB, ALICE) + message(ALICE, BOB, "Hello"))
    # Row level security hides no row from it, and the triggers work as before
    counts = ("select (select count(*) from profiles where bio = 'Hi'), (select count(*) from user_skills), "
              "(select count(*) from swipes where direction = 'like'), "
              "(select count(*) from matches where last_message_id = (select id from messages)), "
              "(select count(*) from reports)")
    assert as_secret_key(counts) == ["1|1|2|1|0"]
    as_secret_key("delete from user_skills;\n" + report(ALICE, BOB))
    assert as_secret_key(counts) == ["1|0|1|0|1"]
    # As an unmatch does
    as_secret_key("delete from matches")


def save_at_the_same_moment(database, session, first_sql, second_sql):
    """Runs each piece of SQL in its own transaction, the second while the first has not committed yet."""
    first = session("first")
    first.stdin.write("begin;\n" + first_sql)
    first.stdin.flush()
    # It has a transaction id once the insert has run, not just the begin
    wait_until(lambda: client_is(database, "first", "state = 'idle in transaction' and backend_xid is not null"),
               "the first transaction has saved its row and not yet committed")
    second = session("second")
    second.stdin.write("begin;\n" + second_sql + "commit;\n\\q\n")
    second.stdin.flush()
    wait_until(lambda: second.poll() is not None
               or client_is(database, "second", "state = 'active' and wait_event_type = 'Lock'"),
               "the second transaction is saved or waits")
    first_output = first.communicate("commit;\n", timeout=30)
    second_output = second.communicate(timeout=30)
    assert first.returncode == 0, first_output
    assert second.returncode == 0, second_output


def test_two_likes_saved_at_the_same_moment_make_a_match(database, session):
    # Each like is saved in its own transaction, and neither can see the other
    # one before it commits. The second like has to wait for the first.
    load_schema_with_alice_and_bob(database)
    save_at_the_same_moment(database, session, like(ALICE, BOB), like(BOB, ALICE))
    matches = psql("-tA", "-c", "select user1_id, user2_id from matches", database=database)
    assert matches.stdout.split() == [f"{ALICE}|{BOB}"]


@pytest.mark.parametrize("setup", ["new", "upgraded"])
@pytest.mark.parametrize("reporter, other", [(ALICE, BOB), (BOB, ALICE)], ids=["Alice reports", "Bob reports"])
@pytest.mark.parametrize("report_first", [False, True], ids=["like first", "report first"])
def test_a_like_saved_at_the_same_moment_as_a_report_makes_no_match(database, session, setup, reporter, other,
                                                                    report_first):
    # The reporter liked the other user before. The other user's like and the
    # report are saved in their own transactions, so that neither sees the
    # other before it commits. Without a wait, the like could make a match that
    # the report never sees. Alice's id sorts before Bob's, and the wait must
    # not depend on which of the two reports.
    load_schema_with_alice_and_bob(database, setup)
    liked = psql("-c", like(reporter, other), database=database)
    assert liked.returncode == 0, liked.stderr
    first, second = like(other, reporter), report(reporter, other)
    if report_first:
        first, second = second, first
    save_at_the_same_moment(database, session, first, second)
    swipes = psql("-tA", "-c", "select swiper_id, direction from swipes order by direction", database=database)
    assert swipes.stdout.split() == [f"{other}|like", f"{reporter}|pass"]
    counts = psql("-tA", "-c", "select (select count(*) from matches), (select count(*) from reports)",
                  database=database)
    assert counts.stdout.split() == ["0|1"]


def test_a_report_that_waits_for_the_lock_and_a_like_from_the_reporter_do_not_wait_for_each_other(database, session):
    # Bob's like of Alice holds the pair's lock until it commits, and Alice
    # reports Bob at that moment, so her report waits for the lock. Her own
    # like of Bob, sent from another tab, then waits for the pass that her
    # report has saved. A report that took the lock before it saved the pass
    # would let her like save its swipe and then wait for the lock, which her
    # report would hold while it waited for that swipe.
    load_schema_with_alice_and_bob(database)
    his_like = session("his like")
    his_like.stdin.write("begin;\n" + like(BOB, ALICE))
    his_like.stdin.flush()
    wait_until(lambda: client_is(database, "his like", "state = 'idle in transaction' and backend_xid is not null"),
               "his like is saved and not committed")
    clients = {}
    for name, sql in (("her report", report(ALICE, BOB)), ("her like", like(ALICE, BOB))):
        clients[name] = session(name)
        # Errors then give their code, which does not depend on the server's language
        clients[name].stdin.write("\\set VERBOSITY sqlstate\n" + sql + "\\q\n")
        clients[name].stdin.flush()
        wait_until(lambda: client_is(database, name, "state = 'active' and wait_event_type = 'Lock'"),
                   f"{name} waits")
    his_output = his_like.communicate("commit;\n", timeout=30)
    report_output = clients["her report"].communicate(timeout=30)
    like_output = clients["her like"].communicate(timeout=30)
    assert his_like.returncode == 0, his_output
    assert clients["her report"].returncode == 0, report_output
    # Her report has made her swipe on Bob a pass, so her like is one swipe too
    # many. It fails as a unique violation, 23505, and not as a deadlock, 40P01.
    assert clients["her like"].returncode != 0
    assert like_output[1].split()[-2:] == ["ERROR:", "23505"], like_output
    swipes = psql("-tA", "-c", "select swiper_id, direction from swipes order by direction", database=database)
    assert swipes.stdout.split() == [f"{BOB}|like", f"{ALICE}|pass"]
    counts = psql("-tA", "-c", "select (select count(*) from matches), (select count(*) from reports)",
                  database=database)
    assert counts.stdout.split() == ["0|1"]


def add_skills(database, names):
    """Saves a skill for each of the names, in their order."""
    literal = json.dumps(names, ensure_ascii=False).replace("'", "''")
    added = psql("-c", "insert into skills (name) select name from json_array_elements_text("
                       f"'{literal}') with ordinality as names (name, place) order by place", database=database)
    assert added.returncode == 0, added.stderr


def match_names(database):
    result = psql("-tA", "-c", "select json_object_agg(name, match_name) from skills", database=database)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("setup", ["new", "upgraded"])
def test_every_spelling_of_a_skill_gets_the_same_match_name(database, setup):
    expected = {"Python": "python", "python": "python", " PYTHON ": "python", "Python 3": "python 3",
                "Bass Guitar": "bass guitar", "\tbass \n  GUITAR": "bass guitar", "BassGuitar": "bassguitar",
                "C++ (a, 'b')": "c++ (a, 'b')", "  ": ""}
    # Before the upgrade a project has skills already
    load_schema_with_alice_and_bob(database, "old" if setup == "upgraded" else "new")
    add_skills(database, list(expected))
    if setup == "upgraded":
        for _ in range(2):
            upgraded = psql("-c", upgrade_part(), database=database)
            assert upgraded.returncode == 0, upgraded.stderr
    assert match_names(database) == expected
    # The in-memory Supabase of the other tests gives them the same
    assert {name: fake_supabase.match_name(name) for name in expected} == expected

    renamed = psql("-c", "update skills set name = 'RUST' where name = 'Python'", database=database)
    assert renamed.returncode == 0, renamed.stderr
    assert match_names(database)["RUST"] == "rust"
    # Only the database writes it. 428C9 is generated_always.
    written = psql("-v", "VERBOSITY=sqlstate", "-c", "insert into skills (name, match_name) values ('Go', 'go')",
                   database=database)
    assert written.stderr.split()[-1] == "428C9"


def test_the_upgrade_takes_a_name_that_is_longer_in_small_letters(database):
    # Older versions of the API saved any name that fits into the index of the
    # names. This one just fits, and each of its first letters takes one byte
    # more as a small letter.
    load_schema_with_alice_and_bob(database, "old")
    digits = "".join(hashlib.sha256(bytes([number])).hexdigest() for number in range(41))
    long_name = "\N{LATIN CAPITAL LETTER A WITH STROKE}" * 40 + digits[:2608]
    add_skills(database, [long_name])
    upgraded = psql("-c", upgrade_part(), database=database)
    assert upgraded.returncode == 0, upgraded.stderr
    assert list(match_names(database)) == [long_name]


@pytest.mark.parametrize("setup", ["new", "upgraded"])
def test_postgresql_suggests_the_same_skills_as_the_in_memory_supabase(database, setup):
    load_schema_with_alice_and_bob(database, setup)
    ids = {"alice": ALICE, "bob": BOB}
    for number, name in enumerate(test_suggestions.LISTS.keys() - ids.keys()):
        ids[name] = f"00000000-0000-4000-8000-{number:012}"
        added = psql("-c", f"insert into auth.users (id, email) values ('{ids[name]}', '{name}@example.com')",
                     database=database)
        assert added.returncode == 0, added.stderr
    add_skills(database, list(dict.fromkeys(skill for _, skill, _ in test_suggestions.links())))
    linked = psql("-c", "".join(
        f"insert into user_skills (user_id, skill_id, type) select '{ids[person]}', id, '{kind}' from skills"
        f" where name = '{skill}';\n" for person, skill, kind in test_suggestions.links()), database=database)
    assert linked.returncode == 0, linked.stderr

    result = psql("-tA", "-c", "set role service_role", "-c", f"""
        select json_agg((select coalesce(json_agg(json_build_array(name, teachers, learners)), '[]')
                         from suggest_skills(search ->> 1, '{ALICE}', search ->> 0, 20)))
        from json_array_elements('{json.dumps(list(test_suggestions.SUGGESTIONS))}') as search""", database=database)
    assert result.returncode == 0, result.stderr
    found = [[tuple(suggestion) for suggestion in suggestions] for suggestions in json.loads(result.stdout)]
    assert dict(zip(test_suggestions.SUGGESTIONS, found, strict=True)) == test_suggestions.SUGGESTIONS
    first = psql("-tA", "-c", f"select name from suggest_skills('g', '{ALICE}', 'teach', 1)", database=database)
    assert first.stdout == "Guitar\n"


@pytest.mark.parametrize("defaults", ["closed to all roles", "open to all roles"])
def test_only_the_secret_key_may_ask_for_suggestions(database, defaults):
    # PostgreSQL lets everyone run a new function, and Supabase projects from
    # before 2026 also open it to each role by name
    load_schema_with_alice_and_bob(database, "old")
    if defaults == "open to all roles":
        opened = psql("-c", "alter default privileges in schema public"
                            " grant all on functions to anon, authenticated, service_role", database=database)
        assert opened.returncode == 0, opened.stderr
    upgraded = psql("-c", upgrade_part(), database=database)
    assert upgraded.returncode == 0, upgraded.stderr
    allowed = psql("-tA", "-c", "select role from unnest(array['anon', 'authenticated', 'service_role']) as role"
                   " where has_function_privilege(role, 'suggest_skills(text, uuid, text, integer)', 'execute')",
                   database=database)
    assert allowed.stdout.split() == ["service_role"]


def message(sender, receiver, content, message_id=None):
    if message_id is None:
        return (f"insert into messages (sender_id, receiver_id, content) "
                f"values ('{sender}', '{receiver}', '{content}');\n")
    return (f"insert into messages (id, sender_id, receiver_id, content) overriding system value "
            f"values ({message_id}, '{sender}', '{receiver}', '{content}');\n")


def last_message_ids(database):
    result = psql("-tA", "-c", "select user1_id, user2_id, last_message_id from matches order by id",
                  database=database)
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


def message_id(database, content):
    result = psql("-tA", "-c", f"select id from messages where content = '{content}'", database=database)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_the_upgrade_gives_matches_the_newest_of_their_messages(database):
    # The older schema.sql has no last message column. Alice and Bob match and
    # write to each other before the upgrade, and their pair is also stored
    # the other way round, which the schema allows.
    load_schema_with_alice_and_bob(database, "old")
    before = psql("-c", like(ALICE, BOB) + like(BOB, ALICE)
                  + f"insert into matches (user1_id, user2_id) values ('{BOB}', '{ALICE}');\n"
                  + message(ALICE, BOB, "first") + message(BOB, ALICE, "second") + message(ALICE, BOB, "third")
                  + f"insert into messages (sender_id, receiver_id, content) values ('{BOB}', null, 'lost');\n",
                  database=database)
    assert before.returncode == 0, before.stderr
    upgraded = psql("-c", upgrade_part(), database=database)
    assert upgraded.returncode == 0, upgraded.stderr
    third = message_id(database, "third")
    assert last_message_ids(database) == [f"{ALICE}|{BOB}|{third}", f"{BOB}|{ALICE}|{third}"]

    # Messages after the upgrade move it on, and running the upgrade again
    # changes nothing
    added = psql("-c", message(BOB, ALICE, "fourth"), database=database)
    assert added.returncode == 0, added.stderr
    fourth = message_id(database, "fourth")
    again = psql("-c", upgrade_part(), database=database)
    assert again.returncode == 0, again.stderr
    assert last_message_ids(database) == [f"{ALICE}|{BOB}|{fourth}", f"{BOB}|{ALICE}|{fourth}"]


@pytest.mark.parametrize("first_id, second_id", [(1, 2), (2, 1)], ids=["newest last", "newest first"])
def test_two_messages_saved_at_the_same_moment_leave_the_newest_on_the_match(database, session, first_id,
                                                                            second_id):
    # The second message's trigger waits for the match row that the first one
    # changed, and then has to keep the greater id, whichever came first
    load_schema_with_alice_and_bob(database)
    liked = psql("-c", like(ALICE, BOB) + like(BOB, ALICE), database=database)
    assert liked.returncode == 0, liked.stderr
    save_at_the_same_moment(database, session, message(ALICE, BOB, "from Alice", first_id),
                            message(BOB, ALICE, "from Bob", second_id))
    assert last_message_ids(database) == [f"{ALICE}|{BOB}|2"]


def delete_message(content):
    return f"delete from messages where content = '{content}';\n"


def alice_and_bob_talk(database, *contents):
    """Loads schema.sql and lets Alice and Bob match and write the messages in turn, Alice first."""
    load_schema_with_alice_and_bob(database)
    messages = [message(*((ALICE, BOB) if number % 2 == 0 else (BOB, ALICE)), content)
                for number, content in enumerate(contents)]
    talked = psql("-c", like(ALICE, BOB) + like(BOB, ALICE) + "".join(messages), database=database)
    assert talked.returncode == 0, talked.stderr


@pytest.mark.parametrize("first, second", [("third", "second"), ("second", "third")],
                         ids=["newest first", "newest last"])
def test_two_messages_deleted_at_the_same_moment_leave_the_newest_one_left_on_the_match(database, session, first,
                                                                                       second):
    # The second delete has to wait for the first one. If it did not, one of
    # them could give the match the message that the other one deletes.
    alice_and_bob_talk(database, "first", "second", "third")
    save_at_the_same_moment(database, session, delete_message(first), delete_message(second))
    assert last_message_ids(database) == [f"{ALICE}|{BOB}|{message_id(database, 'first')}"]


@pytest.mark.parametrize("saved_first", [True, False], ids=["saved first", "deleted first"])
def test_a_message_saved_at_the_same_moment_as_the_newest_is_deleted_becomes_the_last(database, session,
                                                                                      saved_first):
    alice_and_bob_talk(database, "first", "second")
    sql = [message(ALICE, BOB, "third"), delete_message("second")]
    save_at_the_same_moment(database, session, *(sql if saved_first else reversed(sql)))
    assert last_message_ids(database) == [f"{ALICE}|{BOB}|{message_id(database, 'third')}"]


@pytest.mark.parametrize("setup", ["new", "upgraded"])
def test_deleting_an_account_with_a_conversation_deletes_its_match_and_messages(database, setup):
    # Deleting the account deletes its match and its messages in the same
    # statement, while the message trigger looks for the match
    load_schema_with_alice_and_bob(database, setup)
    talked = psql("-c", like(ALICE, BOB) + like(BOB, ALICE) + message(ALICE, BOB, "Hi") + message(BOB, ALICE, "Hello"),
                  database=database)
    assert talked.returncode == 0, talked.stderr
    deleted = psql("-c", f"delete from auth.users where id = '{BOB}'", database=database)
    assert deleted.returncode == 0, deleted.stderr
    counts = psql("-tA", "-c", "select (select count(*) from matches), (select count(*) from messages), "
                  "(select count(*) from profiles)", database=database)
    assert counts.stdout.split() == ["0|0|1"]
