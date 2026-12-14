"""The swipe queue, likes and passes, and mutual matches, through the API."""
import uuid

import backend.database as database


def next_card(api, user):
    response = api.get("/api/swipe", headers=user.headers)
    assert response.status_code == 200
    return response.json()


def swipe(api, user, other_id, direction):
    return api.post("/api/swipe", headers=user.headers, json={"swiped_id": other_id, "direction": direction})


def set_skills(api, user, teach=(), learn=()):
    response = api.post("/api/profile", headers=user.headers,
                        json={"teach_skills": list(teach), "learn_skills": list(learn)})
    assert response.status_code == 200


def add_people(fake, count, name="user"):
    """Adds count profiles straight to the database and returns their ids in id order.

    Their usernames are name followed by their place in that order, from 0.
    """
    ids = sorted(str(uuid.uuid4()) for _ in range(count))
    for number, user_id in enumerate(ids):
        fake.insert("profiles", {"id": user_id, "username": f"{name}{number}"})
    return ids


def add_swipes(fake, user, other_ids, direction="pass"):
    for other_id in other_ids:
        fake.insert("swipes", {"swiper_id": user.id, "swiped_id": other_id, "direction": direction})


def queue_order(api, user):
    """Passes on every card in the queue and returns the usernames in the order they came."""
    order = []
    while (card := next_card(api, user)) is not None:
        order.append(card["username"])
        assert swipe(api, user, card["id"], "pass").status_code == 200
    return order


def test_queue_skips_yourself_and_everyone_already_swiped(api, alice, bob, carol):
    seen = []
    for _ in range(2):
        card = next_card(api, alice)
        assert card["id"] not in seen + [alice.id]
        seen.append(card["id"])
        assert swipe(api, alice, card["id"], "pass").status_code == 200
    assert sorted(seen) == sorted([bob.id, carol.id])
    assert next_card(api, alice) is None


def test_queue_ignores_swipes_saved_without_a_user(api, fake, alice, bob, carol):
    # Earlier versions of the API saved one of these when a swipe had no user id
    fake.insert("swipes", {"swiper_id": alice.id, "swiped_id": None, "direction": "like"})
    assert next_card(api, alice)["id"] == min(bob.id, carol.id)
    # Once alice has skills the ranking runs too, with the same list of people to leave out
    set_skills(api, alice, learn=["Python"])
    set_skills(api, carol, teach=["Python"])
    assert next_card(api, alice)["id"] == carol.id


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
        "can_teach_you": [],
        "wants_to_learn_from_you": [],
    }


def test_queue_puts_people_whose_skills_fit_yours_first(api, fake, alice):
    set_skills(api, alice, teach=["Guitar", "Cooking", "Drawing"], learn=["Python", "Spanish", "Chess"])
    # Signed up in this order, which is the order the queue used before skills counted
    people = {name: fake.add_user(f"{name}@example.com", name)
              for name in ["dave", "erin", "frank", "grace", "heidi", "ivan", "judy"]}
    # Equal fits go by id, so the one who only wants to learn gets the smaller id.
    # Coming second shows that the one who can teach you ranks higher.
    learner, teacher = sorted([people["erin"], people["frank"]], key=lambda user: user.id)
    set_skills(api, learner, learn=["Guitar"])
    set_skills(api, teacher, teach=["Python"])
    set_skills(api, people["grace"], teach=["Python", "Spanish", "Chess"])
    set_skills(api, people["heidi"], teach=["Python"], learn=["Cooking"])
    set_skills(api, people["ivan"], teach=["Spanish"], learn=["Guitar", "Cooking"])
    set_skills(api, people["judy"], learn=["Guitar", "Drawing"])
    # Teaching what you teach or learning what you learn is no fit
    set_skills(api, people["dave"], teach=["Guitar"], learn=["Python"])

    # Two-way swaps first, even with fewer fitting skills (heidi before grace).
    # Then more fitting skills (judy before the teacher), then whoever can teach
    # you more, then everyone else.
    assert queue_order(api, alice) == [
        "ivan", "heidi", "grace", "judy", teacher.username, learner.username, "dave"]


def test_for_equal_counts_whoever_can_teach_you_more_comes_first(api, fake, alice):
    set_skills(api, alice, teach=["Guitar", "Cooking"], learn=["Python", "Spanish"])
    first, second = sorted([fake.add_user(f"{name}@example.com", name) for name in ("pat", "quinn")],
                           key=lambda user: user.id)
    # Both are two-way swaps with three fitting skills, and the smaller id teaches less
    set_skills(api, first, teach=["Python"], learn=["Guitar", "Cooking"])
    set_skills(api, second, teach=["Python", "Spanish"], learn=["Guitar"])
    assert queue_order(api, alice) == [second.username, first.username]


def test_equal_fits_come_in_id_order(api, fake, alice):
    set_skills(api, alice, learn=["Python"])
    # Saved with falling ids, so id order is the reverse of the order they were added
    ids = [str(uuid.UUID(int=number)) for number in range(5, 0, -1)]
    for number, user_id in enumerate(ids):
        fake.insert("profiles", {"id": user_id, "username": f"user{number}"})
        database.save_profile(user_id, "", teach_skills=["Python"], learn_skills=[])
    assert queue_order(api, alice) == ["user4", "user3", "user2", "user1", "user0"]


def test_ranking_reads_every_page_of_skill_links(api, fake, alice, monkeypatch):
    # Supabase returns at most max rows per request, and the ranking reads pages
    # of that size. Here a page holds two links.
    fake.max_rows = 2
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    set_skills(api, alice, teach=["Guitar"], learn=["Python"])
    for number in range(5):
        set_skills(api, fake.add_user(f"user{number}@example.com", f"user{number}"), teach=["Python"])
    # The only two-way swap signed up last, so its links come on the last page
    zed = fake.add_user("zed@example.com", "zed")
    set_skills(api, zed, teach=["Python"], learn=["Guitar"])
    assert next_card(api, alice)["username"] == "zed"


def test_queue_works_after_hundreds_of_swipes(api, fake, alice):
    # Supabase fails a request with more than 16 KB in its URL and headers. The
    # queue once sent the id of everyone already swiped on in its requests, so
    # from about 400 swipes on the next card could not be loaded.
    set_skills(api, alice, learn=["Python"])
    [python] = fake.rows("skills", name="Python")
    teachers = add_people(fake, 500, "teacher")
    for teacher in teachers:
        fake.insert("user_skills", {"user_id": teacher, "skill_id": python["id"], "type": "teach"})
    others = add_people(fake, 500, "other")
    add_swipes(fake, alice, teachers[:-1] + others[:-1])

    card = next_card(api, alice)
    assert (card["id"], card["can_teach_you"]) == (teachers[-1], ["Python"])
    assert swipe(api, alice, card["id"], "like").status_code == 200
    assert next_card(api, alice)["id"] == others[-1]
    assert swipe(api, alice, others[-1], "pass").status_code == 200
    assert next_card(api, alice) is None


def test_queue_never_shows_anyone_twice_after_more_swipes_than_one_read_returns(api, fake, alice, monkeypatch):
    # Supabase returns at most max rows per request, here two. The queue once read
    # only that many swipes, so it showed people again and every swipe on them
    # failed as a repeat.
    fake.max_rows = 2
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    set_skills(api, alice, learn=["Python"])
    teachers = add_people(fake, 6, "teacher")
    for teacher in teachers:
        database.save_profile(teacher, "", teach_skills=["Python"], learn_skills=[])
    others = add_people(fake, 6, "other")
    add_swipes(fake, alice, teachers[:-1] + others[:-1])

    assert next_card(api, alice)["id"] == teachers[-1]
    assert swipe(api, alice, teachers[-1], "pass").status_code == 200
    assert next_card(api, alice)["id"] == others[-1]
    assert swipe(api, alice, others[-1], "pass").status_code == 200
    assert next_card(api, alice) is None


def test_people_whose_skills_do_not_fit_come_in_id_order(api, fake, alice, monkeypatch):
    # In pages of two, so the queue also reads past the first page of profiles
    fake.max_rows = 2
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    set_skills(api, alice, learn=["Python"])
    # Saved with falling ids, so id order is the reverse of the order they were added
    ids = [str(uuid.UUID(int=number)) for number in range(5, 0, -1)]
    for number, user_id in enumerate(ids):
        fake.insert("profiles", {"id": user_id, "username": f"user{number}"})
    assert queue_order(api, alice) == ["user4", "user3", "user2", "user1", "user0"]


def test_queue_reads_only_as_many_profiles_as_it_may_need(api, fake, alice):
    people = add_people(fake, 10)
    add_swipes(fake, alice, people[:3])
    limits = []

    def record_profile_reads(request):
        if request.url.path == "/rest/v1/profiles" and request.url.params.get("select") == "id":
            limits.append(request.url.params.get("limit"))

    fake.before_answer = record_profile_reads
    # Four profiles are left out, alice's and the three she swiped on, so any
    # five profiles hold one to show
    assert next_card(api, alice)["id"] == people[3]
    assert limits == ["5"]


def test_card_says_which_skills_fit_yours(api, alice, bob):
    set_skills(api, alice, teach=["Guitar", "Cooking"], learn=["Python", "Go"])
    set_skills(api, bob, teach=["Go", "Rust", "Python"], learn=["Cooking", "Piano"])
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"], card["wants_to_learn_from_you"]) == (
        "bob", ["Go", "Python"], ["Cooking"])
    assert (card["teach_skills"], card["learn_skills"]) == (["Go", "Rust", "Python"], ["Cooking", "Piano"])

    # Skills match by their exact name, and only in the direction that helps
    set_skills(api, alice, teach=["Rust"], learn=["python", "Piano"])
    card = next_card(api, alice)
    assert (card["can_teach_you"], card["wants_to_learn_from_you"]) == ([], [])


def test_ranking_skips_people_already_swiped_and_falls_back_to_everyone_else(api, alice, bob, carol):
    set_skills(api, alice, learn=["Python"])
    set_skills(api, carol, teach=["Python"])
    assert next_card(api, alice)["username"] == "carol"
    assert swipe(api, alice, carol.id, "like").status_code == 200
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"]) == ("bob", [])
    assert swipe(api, alice, bob.id, "pass").status_code == 200
    assert next_card(api, alice) is None


def test_skill_links_saved_by_older_versions_do_not_break_the_queue(api, fake, alice, bob, carol):
    set_skills(api, alice, learn=["Python", "Go"])
    set_skills(api, bob, teach=["Python"])
    set_skills(api, carol, teach=["Python", "Go"])
    # Older versions of the API could link the same skill to a user more than once.
    # A skill saved twice counts once, so carol with two skills ranks above bob.
    [python] = fake.rows("skills", name="Python")
    for _ in range(2):
        fake.insert("user_skills", {"user_id": bob.id, "skill_id": python["id"], "type": "teach"})
    # Links without a user or a skill, which the schema allows, are left out
    fake.insert("user_skills", {"user_id": None, "skill_id": python["id"], "type": "teach"})
    for user in (alice, bob):
        fake.insert("user_skills", {"user_id": user.id, "skill_id": None, "type": "learn"})

    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"]) == ("carol", ["Python", "Go"])
    assert swipe(api, alice, carol.id, "pass").status_code == 200
    card = next_card(api, alice)
    assert (card["username"], card["learn_skills"], card["can_teach_you"]) == ("bob", [], ["Python"])


def test_blank_skill_names_from_older_versions_never_fit(api, fake, alice, bob, carol):
    # Older versions of the API saved blank skill names. People with no fitting
    # skill come in id order, so a fit would put the second one first.
    first, second = sorted([bob, carol], key=lambda user: user.id)
    blank = fake.insert("skills", {"name": " "})
    fake.insert("user_skills", {"user_id": alice.id, "skill_id": blank["id"], "type": "teach"})
    fake.insert("user_skills", {"user_id": second.id, "skill_id": blank["id"], "type": "learn"})
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"], card["wants_to_learn_from_you"]) == (first.username, [], [])
    assert swipe(api, alice, first.id, "pass").status_code == 200
    card = next_card(api, alice)
    assert (card["username"], card["learn_skills"], card["wants_to_learn_from_you"]) == (second.username, [" "], [])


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


def test_matches_list_hundreds_of_partners_newest_first(api, fake, alice):
    # The list once sent every partner's id in one request, which Supabase fails
    # when its URL and headers hold more than 16 KB, from about 400 matches on
    partners = add_people(fake, 450)
    for partner in partners:
        add_swipes(fake, alice, [partner], "like")
        fake.insert("swipes", {"swiper_id": partner, "swiped_id": alice.id, "direction": "like"})
    usernames = api.get("/api/matches", headers=alice.headers).json()["usernames"]
    assert usernames == [f"user{number}" for number in range(449, -1, -1)]


def test_matches_list_reads_every_page_of_matches(api, fake, alice, monkeypatch):
    # Supabase returns at most max rows per request, here two
    fake.max_rows = 2
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    partners = add_people(fake, 5)
    for partner in reversed(partners):
        fake.insert("matches", {"user1_id": min(alice.id, partner), "user2_id": max(alice.id, partner)})
    usernames = api.get("/api/matches", headers=alice.headers).json()["usernames"]
    assert usernames == ["user0", "user1", "user2", "user3", "user4"]


def test_matches_saved_by_older_versions_do_not_break_the_list(api, fake, alice, bob, carol):
    # The schema allows a match without a partner and the same pair stored both
    # ways. Older versions made a self-match when someone liked their own profile.
    fake.insert("matches", {"user1_id": alice.id, "user2_id": None})
    fake.insert("matches", {"user1_id": alice.id, "user2_id": bob.id})
    fake.insert("matches", {"user1_id": bob.id, "user2_id": alice.id})
    fake.insert("matches", {"user1_id": None, "user2_id": alice.id})
    fake.insert("matches", {"user1_id": alice.id, "user2_id": alice.id})
    assert api.get("/api/matches", headers=alice.headers).json() == {"usernames": ["bob"]}
    assert api.get("/api/matches", headers=carol.headers).json() is None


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


def unmatch(api, user, username):
    return api.delete("/api/matches", headers=user.headers, params={"username": username})


def test_unmatching_ends_the_match_for_both_users(api, fake, alice, bob, carol):
    for other in (bob, carol):
        assert swipe(api, alice, other.id, "like").status_code == 200
        assert swipe(api, other, alice.id, "like").status_code == 200

    response = unmatch(api, bob, "alice")
    assert response.status_code == 200
    assert response.json() == {"success": True}
    assert api.get("/api/matches", headers=alice.headers).json() == {"usernames": ["carol"]}
    assert api.get("/api/matches", headers=bob.headers).json() is None
    assert not database.are_matched(alice.id, bob.id)
    assert database.are_matched(alice.id, carol.id)


def test_unmatched_users_are_never_shown_to_each_other_again(api, fake, alice, bob, carol):
    assert swipe(api, alice, bob.id, "like").status_code == 200
    assert swipe(api, bob, alice.id, "like").status_code == 200
    assert unmatch(api, alice, "bob").status_code == 200

    # Both likes stay, so the queue leaves them out, and a new swipe, which
    # could make a new match, is refused
    assert len(fake.rows("swipes")) == 2
    assert queue_order(api, alice) == ["carol"]
    assert queue_order(api, bob) == ["carol"]
    for user, other in ((alice, bob), (bob, alice)):
        assert swipe(api, user, other.id, "like").status_code == 409
    assert fake.rows("matches") == []


def test_unmatching_removes_a_pair_stored_both_ways(api, fake, alice, bob, carol):
    # The schema allows the same pair stored both ways round
    fake.insert("matches", {"user1_id": alice.id, "user2_id": bob.id})
    fake.insert("matches", {"user1_id": bob.id, "user2_id": alice.id})
    fake.insert("matches", {"user1_id": carol.id, "user2_id": bob.id})
    assert unmatch(api, alice, "bob").status_code == 200
    assert [(row["user1_id"], row["user2_id"]) for row in fake.rows("matches")] == [(carol.id, bob.id)]
    assert api.get("/api/matches", headers=alice.headers).json() is None
    assert api.get("/api/matches", headers=bob.headers).json() == {"usernames": ["carol"]}


def test_unmatching_without_a_match_is_not_found(api, fake, alice, bob, carol):
    # A like that was not returned is no match, and neither is someone else's match
    assert swipe(api, alice, bob.id, "like").status_code == 200
    fake.insert("matches", {"user1_id": bob.id, "user2_id": carol.id})
    for user, username in ((alice, "bob"), (bob, "alice"), (alice, "carol")):
        response = unmatch(api, user, username)
        assert response.status_code == 404
        assert response.json() == {"detail": "You are not matched with this user"}
    assert len(fake.rows("matches")) == 1


def test_a_match_ended_by_one_user_is_not_found_for_the_other(api, fake, alice, bob):
    assert swipe(api, alice, bob.id, "like").status_code == 200
    assert swipe(api, bob, alice.id, "like").status_code == 200
    assert unmatch(api, alice, "bob").status_code == 200
    for user, username in ((alice, "bob"), (bob, "alice")):
        response = unmatch(api, user, username)
        assert response.status_code == 404
        assert response.json() == {"detail": "You are not matched with this user"}


def test_unmatching_an_unknown_user_is_not_found(api, fake, alice, bob):
    assert swipe(api, alice, bob.id, "like").status_code == 200
    assert swipe(api, bob, alice.id, "like").status_code == 200
    response = unmatch(api, alice, "nobody")
    assert response.status_code == 404
    assert response.json() == {"detail": "User not found"}
    assert len(fake.rows("matches")) == 1


def test_unmatching_needs_a_username_that_can_be_stored(api, fake, alice, bob):
    assert swipe(api, alice, bob.id, "like").status_code == 200
    assert swipe(api, bob, alice.id, "like").status_code == 200
    assert api.delete("/api/matches", headers=alice.headers).status_code == 422
    response = unmatch(api, alice, "bob\x00")
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "Text cannot contain NUL characters"
    assert len(fake.rows("matches")) == 1
