"""Reporting another user through the API, which also keeps the two users apart."""
import pytest
from postgrest.exceptions import APIError

import backend.database as database
import main
from fake_supabase import PostgrestError
from test_matching import queue_order, swipe
from test_messages import match, read, send


def report(api, user, username, reason="spam", **fields):
    return api.post("/api/reports", headers=user.headers, json={"username": username, "reason": reason, **fields})


def reports(fake):
    return [(row["reporter_id"], row["reported_id"], row["reason"], row["details"]) for row in fake.rows("reports")]


def swipes_between(fake, user, other):
    return [row["direction"] for row in fake.rows("swipes", swiper_id=user.id, swiped_id=other.id)]


def test_a_report_from_the_swipe_card_is_saved_and_works_as_a_pass(api, fake, alice, bob, carol):
    response = report(api, alice, "bob", "fake_profile", details="Uses photos of someone else")
    assert response.status_code == 200
    assert response.json() == {"success": True}
    assert reports(fake) == [(alice.id, bob.id, "fake_profile", "Uses photos of someone else")]
    assert fake.rows("reports")[0]["created_at"] is not None

    # Alice never sees bob again, and a like from bob makes no match
    assert swipes_between(fake, alice, bob) == ["pass"]
    assert queue_order(api, alice) == ["carol"]
    assert swipe(api, bob, alice.id, "like").status_code == 200
    assert fake.rows("matches") == []
    assert api.get("/api/matches", headers=bob.headers).json() is None


def test_reporting_a_match_ends_it_for_both_and_they_cannot_match_again(api, fake, alice, bob, carol):
    match(api, alice, bob)
    match(api, alice, carol)
    assert send(api, bob, "alice", "Hi Alice").status_code == 200

    assert report(api, alice, "bob", "harassment").status_code == 200
    assert api.get("/api/matches", headers=alice.headers).json() == {"usernames": ["carol"]}
    assert api.get("/api/matches", headers=bob.headers).json() is None
    # The conversation closes for both and its messages stay in the database
    for user, other in ((alice, "bob"), (bob, "alice")):
        assert read(api, user, other).status_code == 403
        assert send(api, user, other, "Hello?").status_code == 403
    assert [row["content"] for row in fake.rows("messages")] == ["Hi Alice"]
    # Alice's like became a pass, and nobody can swipe again to make a new match
    assert swipes_between(fake, alice, bob) == ["pass"]
    assert swipes_between(fake, bob, alice) == ["like"]
    for user, other in ((alice, bob), (bob, alice)):
        assert swipe(api, user, other.id, "like").status_code == 409
    assert queue_order(api, alice) == []
    assert queue_order(api, bob) == ["carol"]
    assert not database.are_matched(alice.id, bob.id)
    assert database.are_matched(alice.id, carol.id)


def test_reporting_someone_you_liked_turns_the_like_into_a_pass(api, fake, alice, bob):
    # Bob has not swiped on alice yet. Her like would make a match as soon as
    # he liked her back, so the report turns it into a pass.
    assert swipe(api, alice, bob.id, "like").status_code == 200
    assert report(api, alice, "bob").status_code == 200
    assert swipes_between(fake, alice, bob) == ["pass"]
    assert swipe(api, bob, alice.id, "like").status_code == 200
    assert fake.rows("matches") == []
    assert api.get("/api/matches", headers=bob.headers).json() is None


def test_a_report_ends_a_match_stored_either_way_round(api, fake, alice, bob, carol):
    # The schema allows the same pair stored both ways round
    fake.insert("matches", {"user1_id": alice.id, "user2_id": bob.id})
    fake.insert("matches", {"user1_id": bob.id, "user2_id": alice.id})
    fake.insert("matches", {"user1_id": carol.id, "user2_id": bob.id})
    assert report(api, bob, "alice", "other").status_code == 200
    assert [(row["user1_id"], row["user2_id"]) for row in fake.rows("matches")] == [(carol.id, bob.id)]


def test_details_are_optional(api, fake, alice, bob):
    assert report(api, alice, "bob", "inappropriate").status_code == 200
    assert reports(fake) == [(alice.id, bob.id, "inappropriate", "")]


@pytest.mark.parametrize("reason", ["spam", "harassment", "inappropriate", "fake_profile", "other"])
def test_every_reason_is_saved(api, fake, alice, bob, reason):
    assert report(api, alice, "bob", reason).status_code == 200
    assert reports(fake) == [(alice.id, bob.id, reason, "")]


def test_a_repeated_report_is_a_conflict_that_keeps_the_first(api, fake, alice, bob):
    match(api, alice, bob)
    assert report(api, alice, "bob", "spam", details="First").status_code == 200
    swipes = fake.rows("swipes")
    response = report(api, alice, "bob", "harassment", details="Second")
    assert response.status_code == 409
    assert response.json() == {"detail": "You have already reported this user"}
    assert reports(fake) == [(alice.id, bob.id, "spam", "First")]
    assert fake.rows("swipes") == swipes
    assert fake.rows("matches") == []


def test_a_report_and_what_it_changes_are_saved_in_one_write(api, fake, alice, bob):
    # The database makes the pass and ends the match in the same transaction as
    # the report, so a failure can never save the report without them
    match(api, alice, bob)
    sent = []
    fake.before_answer = lambda request: sent.append((request.method, request.url.path))
    assert report(api, alice, "bob").status_code == 200
    assert [(method, path) for method, path in sent if method != "GET"] == [("POST", "/rest/v1/reports")]
    assert swipes_between(fake, alice, bob) == ["pass"]
    assert fake.rows("matches") == []


def test_both_users_can_report_each_other(api, fake, alice, bob):
    match(api, alice, bob)
    assert report(api, alice, "bob", "spam").status_code == 200
    assert report(api, bob, "alice", "harassment").status_code == 200
    assert reports(fake) == [(alice.id, bob.id, "spam", ""), (bob.id, alice.id, "harassment", "")]
    assert sorted(row["direction"] for row in fake.rows("swipes")) == ["pass", "pass"]


def test_nothing_changes_when_the_report_cannot_be_saved(api, fake, alice, bob, monkeypatch):
    match(api, alice, bob)
    swipes = fake.rows("swipes")
    insert_all = fake._insert_all

    def database_too_busy_for_reports(table_name, new_rows):
        if table_name == "reports":
            raise PostgrestError(503, "53300", "sorry, too many clients already")
        return insert_all(table_name, new_rows)

    monkeypatch.setattr(fake, "_insert_all", database_too_busy_for_reports)
    with pytest.raises(APIError) as caught:
        report(api, alice, "bob")
    assert caught.value.code == "53300"
    assert fake.rows("reports") == []
    assert fake.rows("swipes") == swipes
    assert database.are_matched(alice.id, bob.id)


def test_reporting_yourself_is_refused(api, fake, alice, bob):
    response = report(api, alice, "alice")
    assert response.status_code == 400
    assert response.json() == {"detail": "You cannot report yourself"}
    assert fake.rows("reports") == []
    assert fake.rows("swipes") == []


def test_reporting_an_unknown_user_is_not_found(api, fake, alice, bob):
    match(api, alice, bob)
    response = report(api, alice, "nobody")
    assert response.status_code == 404
    assert response.json() == {"detail": "User not found"}
    assert fake.rows("reports") == []
    assert database.are_matched(alice.id, bob.id)


def test_reporting_without_a_profile_row_is_not_found(api, fake, bob):
    ghost = fake.add_user("ghost@example.com", "ghost", with_profile=False)
    response = report(api, ghost, "bob")
    assert response.status_code == 404
    assert response.json() == {"detail": "Profile not found"}
    assert fake.rows("reports") == []
    assert fake.rows("swipes") == []


@pytest.mark.parametrize("body", [
    {"reason": "spam"},
    {"username": "bob"},
    {"username": "bob", "reason": "rude"},
    {"username": "bob", "reason": "Spam"},
    {"username": "bob", "reason": None},
    {"username": ["bob"], "reason": "spam"},
    {"username": "bob", "reason": "spam", "details": None},
    {"username": "bob", "reason": "spam", "details": 5},
])
def test_a_report_needs_a_username_and_a_known_reason(api, fake, alice, bob, body):
    response = api.post("/api/reports", headers=alice.headers, json=body)
    assert response.status_code == 422
    assert fake.rows("reports") == []
    assert fake.rows("swipes") == []


@pytest.mark.parametrize("body, message", [
    ({"username": "bob\x00", "reason": "spam"}, "Text cannot contain NUL characters"),
    ({"username": "bob", "reason": "spam", "details": "a\x00b"}, "Text cannot contain NUL characters"),
])
def test_text_that_postgresql_cannot_store_is_refused(api, fake, alice, bob, body, message):
    response = api.post("/api/reports", headers=alice.headers, json=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == message
    assert fake.rows("reports") == []


def test_report_details_have_a_length_limit(api, fake, alice, bob, carol):
    longest = "x" * main.MAX_REPORT_DETAILS_LENGTH
    response = report(api, alice, "bob", details=longest + "x")
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "Report details can have at most 1,000 characters"
    assert fake.rows("reports") == []
    assert report(api, alice, "bob", details=longest).status_code == 200
    # Characters count, not bytes
    emoji = "\N{GRINNING FACE}" * main.MAX_REPORT_DETAILS_LENGTH
    assert report(api, alice, "carol", details=emoji).status_code == 200
    assert [row["details"] for row in fake.rows("reports")] == [longest, emoji]


def test_the_report_dialog_checks_the_same_limit(api):
    script = api.get("/static/report.js").text
    assert f"const MAX_REPORT_DETAILS_LENGTH = {main.MAX_REPORT_DETAILS_LENGTH};" in script
    for reason in ("spam", "harassment", "inappropriate", "fake_profile", "other"):
        assert f"['{reason}', " in script
