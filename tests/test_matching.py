"""The swipe queue, likes and passes, and mutual matches, through the API."""
import uuid

import backend.database as database


def next_card(api, user):
    response = api.get("/api/swipe", headers=user.headers)
    assert response.status_code == 200
    return response.json()


def swipe(api, user, other_id, direction):
    return api.post("/api/swipe", headers=user.headers, json={"swiped_id": other_id, "direction": direction})


def test_queue_skips_yourself_and_everyone_already_swiped(api, alice, bob, carol):
    seen = []
    for _ in range(2):
        card = next_card(api, alice)
        assert card["id"] not in seen + [alice.id]
        seen.append(card["id"])
        assert swipe(api, alice, card["id"], "pass").status_code == 200
    assert sorted(seen) == sorted([bob.id, carol.id])
    assert next_card(api, alice) is None


def test_queue_ignores_swipes_saved_without_a_user(api, fake, alice, bob):
    # Earlier versions of the API saved one of these when a swipe had no user id
    fake.insert("swipes", {"swiper_id": alice.id, "swiped_id": None, "direction": "like"})
    assert next_card(api, alice)["id"] == bob.id


def test_queue_is_empty_when_nobody_else_has_signed_up(api, alice):
    assert next_card(api, alice) is None
    assert database.get_next_swipe(alice.id) is None


def test_card_shows_the_profile_and_both_skill_lists(api, fake, alice, bob):
    api.post("/api/profile", headers=bob.headers,
             json={"bio": "Guitar teacher", "teach_skills": ["Guitar"], "learn_skills": ["Python", "Go"]})
    assert next_card(api, alice) == {
        "id": bob.id,
        "is_match": False,
        "username": "bob",
        "bio": "Guitar teacher",
        "teach_skills": ["Guitar"],
        "learn_skills": ["Python", "Go"],
    }


def test_card_says_when_liking_back_makes_a_match(api, fake, alice, bob, carol):
    assert swipe(api, bob, alice.id, "like").status_code == 200
    assert swipe(api, carol, alice.id, "pass").status_code == 200
    cards = {}
    for _ in range(2):
        card = next_card(api, alice)
        cards[card["username"]] = card["is_match"]
        swipe(api, alice, card["id"], "pass")
    assert cards == {"bob": True, "carol": False}


def test_mutual_like_creates_one_match_listed_for_both_users(api, fake, alice, bob):
    assert swipe(api, alice, bob.id, "like").status_code == 200
    assert fake.rows("matches") == []
    assert swipe(api, bob, alice.id, "like").status_code == 200

    [match] = fake.rows("matches")
    assert (match["user1_id"], match["user2_id"]) == tuple(sorted([alice.id, bob.id]))
    assert api.get("/api/matches", headers=alice.headers).json() == {"usernames": ["bob"]}
    assert api.get("/api/matches", headers=bob.headers).json() == {"usernames": ["alice"]}
    assert database.are_matched(alice.id, bob.id)
    assert database.are_matched(bob.id, alice.id)


def test_like_answered_with_a_pass_is_not_a_match(api, fake, alice, bob):
    assert swipe(api, alice, bob.id, "like").status_code == 200
    assert swipe(api, bob, alice.id, "pass").status_code == 200
    assert fake.rows("matches") == []
    assert api.get("/api/matches", headers=alice.headers).json() is None
    assert api.get("/api/matches", headers=bob.headers).json() is None
    assert not database.are_matched(alice.id, bob.id)


def test_matches_list_every_partner(api, alice, bob, carol):
    for other in (bob, carol):
        assert swipe(api, alice, other.id, "like").status_code == 200
        assert swipe(api, other, alice.id, "like").status_code == 200
    usernames = api.get("/api/matches", headers=alice.headers).json()["usernames"]
    assert sorted(usernames) == ["bob", "carol"]
    assert api.get("/api/matches", headers=bob.headers).json() == {"usernames": ["alice"]}


def test_swipe_needs_a_user_id_and_a_known_direction(api, fake, alice, bob):
    for body in ({}, {"direction": "like"}, {"swiped_id": bob.id},
                 {"swiped_id": "not-a-user-id", "direction": "like"},
                 {"swiped_id": bob.id, "direction": "love"}):
        response = api.post("/api/swipe", headers=alice.headers, json=body)
        assert response.status_code == 422, body
    assert fake.rows("swipes") == []


def test_swiping_on_yourself_is_refused(api, fake, alice):
    response = swipe(api, alice, alice.id, "like")
    assert response.status_code == 400
    assert response.json() == {"detail": "You cannot swipe on yourself"}
    assert fake.rows("swipes") == []
    assert fake.rows("matches") == []


def test_swiping_twice_on_the_same_user_is_a_conflict(api, fake, alice, bob):
    assert swipe(api, alice, bob.id, "pass").status_code == 200
    response = swipe(api, alice, bob.id, "like")
    assert response.status_code == 409
    assert response.json() == {"detail": "You have already swiped on this user"}
    assert [row["direction"] for row in fake.rows("swipes")] == ["pass"]


def test_swiping_without_a_profile_row_is_not_found(api, fake, bob):
    user = fake.add_user("old@example.com", with_profile=False)
    response = swipe(api, user, bob.id, "like")
    assert response.status_code == 404
    assert response.json() == {"detail": "Profile not found"}
    assert fake.rows("swipes") == []


def test_swiping_on_an_unknown_user_is_not_found(api, fake, alice):
    response = swipe(api, alice, str(uuid.uuid4()), "like")
    assert response.status_code == 404
    assert response.json() == {"detail": "User not found"}
    assert fake.rows("swipes") == []
