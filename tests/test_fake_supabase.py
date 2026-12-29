"""Checks that the in-memory Supabase answers like PostgREST for the features the app uses.

It also checks the one place where the fake differs on purpose, the secret key
check, and that requests it does not implement fail loudly.
"""
import httpx
import pytest
from postgrest.exceptions import APIError
from supabase import create_client
from supabase.lib.client_options import SyncClientOptions

import backend.database as database
from fake_supabase import UnsupportedRequest, request_head_size


@pytest.fixture
def db():
    return database.supabase


def error_code(call):
    with pytest.raises(APIError) as caught:
        call()
    return caught.value.code


def test_filters_order_and_limit(db, fake, alice, bob, carol):
    rows = db.table("profiles").select("username").not_.in_("id", [alice.id]).order("username", desc=True).execute()
    assert rows.data == [{"username": "carol"}, {"username": "bob"}]
    rows = db.table("profiles").select("username").in_("id", [alice.id, carol.id]).order("username").limit(1).execute()
    assert rows.data == [{"username": "alice"}]
    either = f"and(username.eq.alice,id.eq.{alice.id}),and(username.eq.bob,id.eq.{carol.id})"
    assert db.table("profiles").select("username").or_(either).execute().data == [{"username": "alice"}]
    odd = fake.add_user("odd@example.com", "a,b(c)")
    assert db.table("profiles").select("id").eq("username", "a,b(c)").execute().data == [{"id": odd.id}]


def test_a_null_is_never_in_or_not_in_a_list(db, fake, alice, bob):
    python = fake.insert("skills", {"name": "Python"})
    for user_id in (alice.id, bob.id, None):
        fake.insert("user_skills", {"user_id": user_id, "skill_id": python["id"], "type": "teach"})
    links = db.table("user_skills").select("user_id").eq("type", "teach").in_("skill_id", [python["id"], 0])
    assert len(links.execute().data) == 3
    # As in SQL, the link without a user is neither in a list of users nor "not in" it
    assert links.not_.in_("user_id", [bob.id]).execute().data == [{"user_id": alice.id}]
    rows = db.table("user_skills").select("user_id").in_("user_id", [alice.id, bob.id]).execute().data
    assert sorted(row["user_id"] for row in rows) == sorted([alice.id, bob.id])


def test_an_inner_join_leaves_out_the_rows_that_none_refer_to(db, fake, alice, bob):
    ids = [fake.insert("skills", {"name": name})["id"] for name in ("Go", "Rust", "Zig")]
    links = [fake.insert("user_skills", {"user_id": user.id, "skill_id": skill_id, "type": "teach"})["id"]
             for user, skill_id in ((alice, ids[2]), (bob, ids[2]), (bob, ids[0]), (alice, None))]
    skills = db.table("skills").select("name,user_skills!inner(id)").order("id")
    assert skills.execute().data == [
        {"name": "Go", "user_skills": [{"id": links[2]}]},
        {"name": "Zig", "user_skills": [{"id": links[0]}, {"id": links[1]}]}]
    # The limit of the rows that refer to a row, and the one of the rows themselves
    skills = db.table("skills").select("name,user_skills!inner(id)").order("id").limit(1, foreign_table="user_skills")
    assert [len(skill["user_skills"]) for skill in skills.execute().data] == [1, 1]
    assert [skill["name"] for skill in skills.gt("id", ids[0]).limit(1).execute().data] == ["Zig"]


def test_max_rows_caps_every_read(db, fake, alice, bob, carol):
    fake.max_rows = 2
    profiles = db.table("profiles").select("username").order("username")
    assert profiles.execute().data == [{"username": "alice"}, {"username": "bob"}]
    assert len(db.table("profiles").select("id").limit(3).execute().data) == 2
    assert db.table("profiles").select("username").order("username").limit(1).execute().data == [
        {"username": "alice"}]
    assert db.table("profiles").select("username").order("username").gt("username", "alice").execute().data == [
        {"username": "bob"}, {"username": "carol"}]


def test_in_lists_with_quotes_commas_and_backslashes(db, fake):
    names = ['say "hi"', 'x"y,z', "a,b", "back\\slash", "(paren)"]
    for number, name in enumerate(names):
        fake.add_user(f"user{number}@example.com", name)
    rows = db.table("profiles").select("username").in_("username", names).execute().data
    assert sorted(row["username"] for row in rows) == sorted(names)


def test_single_row_responses(db, alice):
    assert db.table("profiles").select("username").eq("id", alice.id).single().execute().data == {"username": "alice"}
    missing = db.table("profiles").select("*").eq("username", "nobody")
    assert error_code(lambda: missing.single().execute()) == "PGRST116"
    assert db.table("profiles").select("*").eq("username", "nobody").maybe_single().execute() is None


def test_constraint_errors_use_postgresql_codes(db, fake, alice, bob):
    swipe = {"swiper_id": alice.id, "swiped_id": bob.id, "direction": "like"}
    db.table("swipes").insert(swipe).execute()
    assert error_code(lambda: db.table("swipes").insert(swipe).execute()) == "23505"
    assert error_code(lambda: db.table("swipes").insert({**swipe, "swiped_id": alice.id, "direction": "maybe"})
                      .execute()) == "23514"
    assert error_code(lambda: db.table("swipes").insert({"swiper_id": bob.id, "swiped_id": alice.id})
                      .execute()) == "23502"
    unknown = "00000000-0000-4000-8000-000000000000"
    assert error_code(lambda: db.table("swipes").insert({**swipe, "swiped_id": unknown}).execute()) == "23503"
    assert error_code(lambda: db.table("swipes").insert({**swipe, "swiped_id": "bob"}).execute()) == "22P02"
    assert error_code(lambda: db.table("swipes").insert({**swipe, "id": 99}).execute()) == "428C9"
    assert error_code(lambda: db.table("swipes").insert({**swipe, "colour": "red"}).execute()) == "PGRST204"
    assert len(fake.rows("swipes")) == 1


def test_reports_have_the_constraints_of_schema_sql(db, fake, alice, bob):
    report = {"reporter_id": alice.id, "reported_id": bob.id, "reason": "spam"}
    saved = db.table("reports").insert(report).execute().data[0]
    assert saved["details"] == ""
    assert saved["created_at"] is not None
    assert error_code(lambda: db.table("reports").insert(report).execute()) == "23505"
    assert error_code(lambda: db.table("reports").insert({**report, "reporter_id": bob.id, "reported_id": alice.id,
                                                         "reason": "rude"}).execute()) == "23514"
    assert error_code(lambda: db.table("reports").insert({"reporter_id": bob.id, "reason": "spam"})
                      .execute()) == "23502"
    with pytest.raises(APIError) as caught:
        db.table("reports").insert({**report, "reporter_id": bob.id, "reported_id": bob.id}).execute()
    assert caught.value.code == "23514"
    assert caught.value.message == 'new row for relation "reports" violates check constraint "reports_check"'
    assert len(fake.rows("reports")) == 1


def test_values_postgresql_cannot_store_are_refused(db, alice):
    skill = db.table("skills").insert({"name": "Go"}).execute().data[0]
    assert error_code(lambda: db.table("skills").insert({"name": "a\x00b"}).execute()) == "22P05"
    for number in (1.5, float(skill["id"])):
        row = {"user_id": alice.id, "skill_id": number, "type": "teach"}
        assert error_code(lambda: db.table("user_skills").insert(row).execute()) == "22P02"


def test_a_bulk_insert_saves_all_of_its_rows_or_none(db, fake, alice):
    saved = db.table("skills").insert([{"name": "Go"}, {"name": "Rust"}]).execute().data
    assert [row["name"] for row in saved] == ["Go", "Rust"]
    assert saved[0]["id"] < saved[1]["id"]
    assert error_code(lambda: db.table("skills").insert([{"name": "Zig"}, {"name": "Go"}]).execute()) == "23505"
    assert error_code(lambda: db.table("skills").insert([{"name": "Lua"}, {"colour": "red"}]).execute()) == "PGRST204"
    # The database numbers the rows in the order they were sent, not by name
    db.table("skills").insert([{"name": "Zig"}, {"name": "Ada"}]).execute()
    names = db.table("skills").select("name").order("id").execute().data
    assert [row["name"] for row in names] == ["Go", "Rust", "Zig", "Ada"]


def test_a_column_that_only_some_rows_of_a_bulk_insert_have_is_null_in_the_others(db, fake):
    # The bio of a profile has a default, which an insert of one row uses
    one, two, three = ({"id": f"00000000-0000-4000-8000-00000000000{number}", "username": f"user{number}"}
                       for number in (1, 2, 3))
    db.table("profiles").insert(one).execute()
    db.table("profiles").insert([two, {**three, "bio": "Hi"}]).execute()
    assert [row["bio"] for row in fake.rows("profiles")] == ["", None, "Hi"]


def test_a_bulk_insert_can_skip_the_rows_whose_key_is_taken(db, fake, alice):
    python = fake.insert("skills", {"name": "Python"})

    def add(*names, on_conflict="name"):
        rows = [{"name": name} for name in names]
        return db.table("skills").upsert(rows, on_conflict=on_conflict, ignore_duplicates=True).execute().data

    # Only the rows that were added are in the answer
    assert [row["name"] for row in add("Go", "Python", "Rust", "Go")] == ["Go", "Rust"]
    assert add("Python") == []
    assert [row["name"] for row in fake.rows("skills")] == ["Python", "Go", "Rust"]
    assert fake.rows("skills", name="Python") == [python]
    # Other constraints still count, and the column must have a unique key
    assert error_code(lambda: add("Zig", None)) == "23502"
    link = {"user_id": alice.id, "skill_id": python["id"], "type": "teach"}
    links = db.table("user_skills")
    assert error_code(lambda: links.upsert([link], on_conflict="user_id", ignore_duplicates=True).execute()) == "42P10"
    assert error_code(lambda: add("Zig", on_conflict="colour")) == "42703"
    assert len(fake.rows("skills")) == 3


def test_a_row_that_is_skipped_can_still_break_a_constraint(db, fake, alice, bob):
    like = {"swiper_id": alice.id, "swiped_id": bob.id, "direction": "like"}
    fake.insert("swipes", like)

    def add(*rows, on_conflict="swiper_id,swiped_id"):
        swipes = db.table("swipes").upsert(list(rows), on_conflict=on_conflict, ignore_duplicates=True)
        return swipes.execute().data

    # The key can name its columns in any order
    assert add(like) == add(like, on_conflict="swiped_id,swiper_id") == []
    assert error_code(lambda: add({**like, "direction": "maybe"})) == "23514"
    assert error_code(lambda: add({**like, "direction": None})) == "23502"
    # A null is equal to nothing, so a row with one in its key is never taken
    assert len(add({**like, "swiper_id": None}, {**like, "swiper_id": None})) == 2


def test_returned_like_creates_a_match_like_the_trigger(db, fake, alice, bob):
    db.table("swipes").insert({"swiper_id": bob.id, "swiped_id": alice.id, "direction": "like"}).execute()
    db.table("swipes").insert({"swiper_id": alice.id, "swiped_id": bob.id, "direction": "like"}).execute()
    assert [(m["user1_id"], m["user2_id"]) for m in fake.rows("matches")] == [tuple(sorted([alice.id, bob.id]))]


def test_a_report_makes_a_pass_and_ends_a_match_like_the_trigger(db, fake, alice, bob, carol):
    dan = fake.add_user("dan@example.com", "dan")

    def swipes():
        return sorted((row["swiper_id"], row["swiped_id"], row["direction"]) for row in fake.rows("swipes"))

    for first, second in ((alice, bob), (bob, alice), (carol, alice)):
        fake.insert("swipes", {"swiper_id": first.id, "swiped_id": second.id, "direction": "like"})
    # The likes made the match with the smaller id first, and the schema allows the pair the other way round too
    fake.insert("matches", {"user1_id": max(alice.id, bob.id), "user2_id": min(alice.id, bob.id)})
    fake.insert("matches", {"user1_id": dan.id, "user2_id": carol.id})
    db.table("reports").insert({"reporter_id": alice.id, "reported_id": bob.id, "reason": "spam"}).execute()
    db.table("reports").insert({"reporter_id": alice.id, "reported_id": carol.id, "reason": "spam"}).execute()
    assert swipes() == sorted([(alice.id, bob.id, "pass"), (bob.id, alice.id, "like"), (carol.id, alice.id, "like"),
                               (alice.id, carol.id, "pass")])
    assert [(m["user1_id"], m["user2_id"]) for m in fake.rows("matches")] == [(dan.id, carol.id)]
    # A report saved by hand without a reporter changes no swipe
    fake.insert("reports", {"reporter_id": None, "reported_id": dan.id, "reason": "other"})
    assert len(fake.rows("swipes")) == 4


def test_matches_keep_their_newest_message_like_the_triggers(db, fake, alice, bob, carol):
    def last_ids():
        return [(row["user1_id"], row["user2_id"], row["last_message_id"]) for row in fake.rows("matches")]

    def save(sender, receiver):
        row = {"sender_id": sender and sender.id, "receiver_id": receiver and receiver.id, "content": "Hi"}
        return db.table("messages").insert(row).execute().data[0]["id"]

    # The schema allows the same pair stored both ways round
    fake.insert("matches", {"user1_id": alice.id, "user2_id": bob.id})
    fake.insert("matches", {"user1_id": bob.id, "user2_id": alice.id})
    fake.insert("matches", {"user1_id": alice.id, "user2_id": carol.id})
    first, second = save(alice, bob), save(bob, alice)
    save(None, alice)
    save(carol, None)
    assert last_ids() == [(alice.id, bob.id, second), (bob.id, alice.id, second), (alice.id, carol.id, None)]
    # A match saved by hand with a newer id keeps it
    fake.update("matches", {"last_message_id": 1000}, user1_id=alice.id, user2_id=carol.id)
    save(carol, alice)
    assert last_ids()[2] == (alice.id, carol.id, 1000)

    # Deleting the newest message gives the match the one before it, and
    # deleting an older one changes nothing
    db.table("messages").delete().eq("id", second).execute()
    assert last_ids()[:2] == [(alice.id, bob.id, first), (bob.id, alice.id, first)]
    third = save(alice, bob)
    db.table("messages").delete().eq("id", first).execute()
    assert last_ids()[:2] == [(alice.id, bob.id, third), (bob.id, alice.id, third)]
    db.table("messages").delete().eq("id", third).execute()
    assert last_ids()[:2] == [(alice.id, bob.id, None), (bob.id, alice.id, None)]

    # A match made again starts with the newest message the two have
    fourth = save(alice, bob)
    save(bob, None)
    db.table("matches").delete().or_(f"user1_id.eq.{alice.id},user2_id.eq.{alice.id}").execute()
    fake.insert("matches", {"user1_id": bob.id, "user2_id": alice.id, "last_message_id": 1})
    fake.insert("matches", {"user1_id": None, "user2_id": bob.id})
    assert last_ids() == [(bob.id, alice.id, fourth), (None, bob.id, None)]


def test_a_delete_removes_and_returns_only_the_rows_it_selects(db, fake, alice, bob, carol):
    def pairs(rows):
        return sorted((row["user1_id"], row["user2_id"]) for row in rows)

    for first, second in ((alice, bob), (bob, alice), (alice, carol)):
        fake.insert("matches", {"user1_id": first.id, "user2_id": second.id})
    either_way = f"and(user1_id.eq.{alice.id},user2_id.eq.{bob.id}),and(user1_id.eq.{bob.id},user2_id.eq.{alice.id})"
    deleted = db.table("matches").delete().or_(either_way).execute().data
    assert pairs(deleted) == sorted([(alice.id, bob.id), (bob.id, alice.id)])
    assert pairs(fake.rows("matches")) == [(alice.id, carol.id)]
    assert db.table("matches").delete().or_(either_way).execute().data == []
    assert pairs(fake.rows("matches")) == [(alice.id, carol.id)]


def test_embedded_skill_names(db, fake, alice):
    skill = fake.insert("skills", {"name": "Go"})
    fake.insert("user_skills", {"user_id": alice.id, "skill_id": skill["id"], "type": "teach"})
    rows = db.table("user_skills").select("type, skills(name)").eq("user_id", alice.id).execute().data
    assert rows == [{"type": "teach", "skills": {"name": "Go"}}]


def test_the_database_makes_the_match_name_of_a_skill(db, fake):
    saved = db.table("skills").insert({"name": " Bass \n GUITAR "}).execute().data[0]
    assert (saved["name"], saved["match_name"]) == (" Bass \n GUITAR ", "bass guitar")
    fake.update("skills", {"name": "Double Bass"}, id=saved["id"])
    assert fake.rows("skills")[0]["match_name"] == "double bass"
    assert error_code(lambda: db.table("skills").insert({"name": "Go", "match_name": "go"}).execute()) == "428C9"


def test_requests_without_the_secret_key_are_refused(fake, settings):
    # A Supabase project from before 2026 answers the publishable key with no
    # rows, since row level security hides them all. A newer one refuses it, and
    # so does the fake, so using the wrong key fails loudly.
    with httpx.Client(transport=fake) as http:
        public = create_client(settings["SUPABASE_URL"], settings["SUPABASE_PUBLISHABLE_KEY"],
                               options=SyncClientOptions(httpx_client=http))
        assert error_code(lambda: public.table("profiles").select("*").execute()) == "42501"


def test_requests_over_16_kb_fail_like_on_supabase(fake, settings, alice):
    # Supabase's gateway fails a request with more than 16 KB in its URL and headers
    key = settings["SUPABASE_SECRET_KEY"]
    with httpx.Client(transport=fake, base_url=settings["SUPABASE_URL"]) as http:
        def request(filler):
            return http.build_request("GET", "/rest/v1/profiles",
                                      params={"select": "username", "username": "neq." + "x" * filler},
                                      headers={"apikey": key, "Authorization": f"Bearer {key}"})

        room = 16 * 1024 - request_head_size(request(0))
        assert request_head_size(request(room)) == 16 * 1024
        assert http.send(request(room)).json() == [{"username": "alice"}]
        too_long = http.send(request(room + 1))
        assert (too_long.status_code, too_long.text) == (520, "error code: 520")
        fake.max_request_head = None
        assert http.send(request(room + 1)).json() == [{"username": "alice"}]


UNSUPPORTED = {
    "upsert": lambda db: db.table("skills").upsert({"name": "Go"}),
    "upsert on a column": lambda db: db.table("skills").upsert({"name": "Go"}, on_conflict="name"),
    "upsert without a key": lambda db: db.table("skills").upsert({"name": "Go"}, ignore_duplicates=True),
    "bulk insert with defaults": lambda db: db.table("skills").insert([{"name": "Go"}], default_to_null=False),
    "delete with cascades": lambda db: db.table("profiles").delete().eq("username", "alice"),
    "row count": lambda db: db.table("profiles").select("*", count="exact"),
    "alias": lambda db: db.table("profiles").select("name:username"),
    "cast": lambda db: db.table("profiles").select("username::text"),
    "json path": lambda db: db.table("profiles").select("bio->>x"),
    "join hint": lambda db: db.table("user_skills").select("type, skills!inner(name)"),
    "one-to-many embedding": lambda db: db.table("skills").select("name, user_skills(type)"),
    "embedded limit": lambda db: db.table("user_skills").select("type, skills(name)").limit(
        1, foreign_table="skills"),
    "embedded order": lambda db: db.table("skills").select("name, user_skills!inner(id)").order(
        "id", foreign_table="user_skills"),
    "embedded filter": lambda db: db.table("user_skills").select("type, skills(name)").eq("skills.name", "Go"),
    "negated logic tree": lambda db: db.table("profiles").select("*").or_(
        "bio.is.null,not.and(username.eq.a,bio.eq.b)"),
    "pattern filter": lambda db: db.table("profiles").select("*").like("username", "a%"),
    "NUL in a filter": lambda db: db.table("profiles").select("*").eq("username", "a\x00b"),
}


@pytest.mark.parametrize("request_builder", UNSUPPORTED.values(), ids=UNSUPPORTED.keys())
def test_unsupported_requests_fail_loudly(db, alice, request_builder):
    with pytest.raises(UnsupportedRequest):
        request_builder(db).execute()


def test_negated_top_level_logic_trees_fail_loudly(fake, settings):
    key = settings["SUPABASE_SECRET_KEY"]
    with httpx.Client(transport=fake, base_url=settings["SUPABASE_URL"]) as http, \
            pytest.raises(UnsupportedRequest):
        http.get("/rest/v1/profiles?not.or=(username.eq.a,bio.is.null)",
                 headers={"apikey": key, "Authorization": f"Bearer {key}"})


def test_a_bulk_insert_without_its_columns_fails_loudly(fake, settings):
    # The client always names them
    key = settings["SUPABASE_SECRET_KEY"]
    with httpx.Client(transport=fake, base_url=settings["SUPABASE_URL"]) as http, \
            pytest.raises(UnsupportedRequest):
        http.post("/rest/v1/skills", json=[{"name": "Go"}],
                  headers={"apikey": key, "Authorization": f"Bearer {key}"})
