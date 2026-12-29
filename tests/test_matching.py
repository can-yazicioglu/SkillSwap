"""The swipe queue, likes and passes, and mutual matches, through the API."""
import dataclasses
import itertools
import uuid

import pytest
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

import backend.database as database
import fake_supabase
import main
from fake_supabase import PostgrestError
from test_messages import send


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


def listed(api, user):
    """The usernames in the user's matches list, newest match first, or None when there are none.

    It also checks that the entries with each match's last message name the same people.
    """
    response = api.get("/api/matches", headers=user.headers)
    assert response.status_code == 200
    body = response.json()
    if body is None:
        return None
    assert set(body) == {"usernames", "matches"}
    assert sorted(entry["username"] for entry in body["matches"]) == sorted(body["usernames"])
    return body["usernames"]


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

    # Another skill whose name holds the same word does not fit, and a skill
    # fits only in the direction that helps
    set_skills(api, alice, teach=["Rust"], learn=["Python 3", "Piano"])
    card = next_card(api, alice)
    assert (card["can_teach_you"], card["wants_to_learn_from_you"]) == ([], [])


def without_match_names(monkeypatch):
    """Makes the database one set up with an older schema.sql, whose skills have no match_name"""
    skills = fake_supabase.SCHEMA["skills"]
    columns = {name: kind for name, kind in skills.columns.items() if name != "match_name"}
    monkeypatch.setitem(fake_supabase.SCHEMA, "skills", dataclasses.replace(skills, columns=columns, generated={}))


def test_a_skill_fits_whatever_its_capitals_and_spaces(api, fake, alice, bob, carol):
    set_skills(api, alice, teach=["bass guitar", "Cooking"], learn=["python", "SPANISH"])
    set_skills(api, bob, teach=["Spanish"])
    set_skills(api, carol, teach=["PYTHON", "Rust"])
    # Older versions of the API kept extra spaces
    skill = fake.insert("skills", {"name": "Bass  Guitar"})
    fake.insert("user_skills", {"user_id": carol.id, "skill_id": skill["id"], "type": "learn"})
    card = next_card(api, alice)
    # Carol comes first, and her card shows each skill the way she wrote it
    assert (card["username"], card["can_teach_you"], card["wants_to_learn_from_you"]) == (
        "carol", ["PYTHON"], ["Bass  Guitar"])
    assert (card["teach_skills"], card["learn_skills"]) == (["PYTHON", "Rust"], ["Bass  Guitar"])
    # Nobody's own lists change
    assert api.get("/api/profile", headers=alice.headers).json()["learn_skills"] == ["python", "SPANISH"]
    assert swipe(api, alice, carol.id, "pass").status_code == 200
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"]) == ("bob", ["Spanish"])


def test_two_spellings_in_one_list_count_as_one_skill(api, fake, alice, bob, carol):
    # Older versions of the API saved both
    set_skills(api, alice, learn=["Python", "Go"])
    set_skills(api, carol, teach=["Go", "Python"])
    for name in ("python", "Python", "PYTHON"):
        [skill] = fake.rows("skills", name=name) or [fake.insert("skills", {"name": name})]
        fake.insert("user_skills", {"user_id": bob.id, "skill_id": skill["id"], "type": "teach"})
    assert queue_order(api, alice) == ["carol", "bob"]
    fake.tables["swipes"].clear()
    assert swipe(api, alice, carol.id, "pass").status_code == 200
    card = next_card(api, alice)
    assert (card["teach_skills"], card["can_teach_you"]) == (["python", "Python", "PYTHON"], ["python"])


def test_a_database_without_match_names_fits_skills_by_their_exact_names(api, alice, bob, carol, monkeypatch):
    # A project set up with an older schema.sql has no such column until it
    # runs the upgrade
    without_match_names(monkeypatch)
    set_skills(api, alice, teach=["Cooking"], learn=["python", "Go"])
    set_skills(api, bob, teach=["Python"], learn=["cooking"])
    set_skills(api, carol, teach=["Go", "Python"], learn=["Cooking"])
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"], card["wants_to_learn_from_you"]) == (
        "carol", ["Go"], ["Cooking"])
    assert swipe(api, alice, carol.id, "pass").status_code == 200
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"], card["wants_to_learn_from_you"]) == ("bob", [], [])


@pytest.mark.parametrize("character", ["x", '"', "\\", "\N{GRINNING FACE}"],
                         ids=["letter", "quote", "backslash", "emoji"])
def test_ranking_works_with_the_longest_skill_lists(api, alice, bob, carol, character):
    # The names go into the URLs of the requests that look for their other
    # spellings, where one character can take 12 bytes, and Supabase fails a
    # request with more than 16 KB in its URL and headers
    names = [str(number).ljust(main.MAX_SKILL_LENGTH, character) for number in range(100, 100 + 2 * main.MAX_SKILLS)]
    offered, wanted = names[:main.MAX_SKILLS], names[main.MAX_SKILLS:]
    set_skills(api, alice, teach=offered, learn=wanted)
    first, second = sorted([bob, carol], key=lambda user: user.id)
    # Two fitting skills whose names go out in different requests
    set_skills(api, second, teach=[wanted[0], wanted[-1]])
    set_skills(api, first, learn=[offered[-1]])
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"]) == (second.username, [wanted[0], wanted[-1]])
    assert swipe(api, alice, second.id, "pass").status_code == 200
    card = next_card(api, alice)
    assert (card["username"], card["wants_to_learn_from_you"]) == (first.username, [offered[-1]])


def test_a_card_takes_a_few_requests_however_many_skills_you_have(api, fake, alice, bob):
    set_skills(api, alice, teach=[f"Something to teach {number}" for number in range(main.MAX_SKILLS)],
               learn=[f"Something to learn {number}" for number in range(main.MAX_SKILLS)])
    set_skills(api, bob, teach=["something to learn 7"])
    # Spellings stay in the table when nobody lists them any more, or when
    # someone saves one after the other
    fake.tables["skills"].extend({"id": number, "name": f"Unused {number}", "match_name": "something to learn 7"}
                                 for number in range(10**6, 10**6 + 2 * database.PAGE_SIZE))
    requests = []
    fake.before_answer = lambda request: requests.append(request.url)
    assert next_card(api, alice)["can_teach_you"] == ["something to learn 7"]
    # The sign-in, who alice has swiped on, her skills, their other spellings,
    # who teaches or learns them, bob's like, his skills and his profile
    assert [url.path.rpartition("/")[2] for url in requests] == [
        "user", "swipes", "user_skills", "skills", "user_skills", "user_skills", "swipes", "user_skills", "profiles"]
    # Thousands of people can list a skill, so only the first one comes with it,
    # and the order keeps PostgreSQL from reading all skills by their primary key
    assert requests[3].params["user_skills.limit"] == "1"
    assert requests[3].params["order"].startswith("id.asc.nullsfirst")


def add_link(fake, user, name, kind):
    """Adds a skill to one of the user's lists as older versions of the API did, without checking its name."""
    [skill] = fake.rows("skills", name=name) or [fake.insert("skills", {"name": name})]
    fake.insert("user_skills", {"user_id": user.id, "skill_id": skill["id"], "type": kind})


@pytest.mark.parametrize("schema", ["current", "older"])
def test_a_name_that_is_too_long_for_a_url_fits_when_it_is_exactly_the_same(api, fake, alice, bob, carol, monkeypatch,
                                                                            schema):
    python = "PYTHON"
    if schema == "older":
        without_match_names(monkeypatch)
        python = "Python"
    # Older versions of the API saved names of any length
    long_name = "a" * 16_500
    first, second = sorted([bob, carol], key=lambda user: user.id)
    for user, kind, names in ((alice, "learn", ["Python", long_name]), (first, "learn", ["Go"]),
                              (second, "teach", [python, long_name])):
        for name in names:
            add_link(fake, user, name, kind)
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"]) == (second.username, [python, long_name])
    # The other skills still fit without it
    fake.tables["user_skills"].pop()
    card = next_card(api, alice)
    assert (card["username"], card["can_teach_you"]) == (second.username, [python])


def test_a_skill_with_very_many_spellings_fits(api, fake, alice, bob, carol):
    # 1,024 are more than one page of rows, and the ids are so long that all of
    # them take more room than a URL has
    fake.max_rows = 1000
    spellings = ["".join(letters) for letters in itertools.product(*zip("basketball", "BASKETBALL"))]
    fake.tables["skills"].extend({"id": skill_id, "name": name, "match_name": "basketball"}
                                 for skill_id, name in enumerate(spellings, start=10**14))
    first, second = sorted([bob, carol], key=lambda user: user.id)
    # Each is in a list, here all in that of someone who does not fit
    fake.tables["user_skills"].extend({"id": number, "user_id": first.id, "skill_id": skill["id"], "type": "teach"}
                                      for number, skill in enumerate(fake.tables["skills"], start=10**6))
    set_skills(api, alice, teach=[spellings[0]])
    set_skills(api, second, learn=[spellings[-1]])
    card = next_card(api, alice)
    assert (card["username"], card["wants_to_learn_from_you"]) == (second.username, [spellings[-1]])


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
    assert listed(api, alice) == ["bob"]
    assert listed(api, bob) == ["alice"]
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
    assert sorted(listed(api, alice)) == ["bob", "carol"]
    assert listed(api, bob) == ["alice"]


def test_matches_list_hundreds_of_partners_newest_first(api, fake, alice):
    # The list once sent every partner's id in one request, which Supabase fails
    # when its URL and headers hold more than 16 KB, from about 400 matches on
    partners = add_people(fake, 450)
    for partner in partners:
        add_swipes(fake, alice, [partner], "like")
        fake.insert("swipes", {"swiper_id": partner, "swiped_id": alice.id, "direction": "like"})
    assert listed(api, alice) == [f"user{number}" for number in range(449, -1, -1)]


def test_matches_list_reads_every_page_of_matches(api, fake, alice, monkeypatch):
    # Supabase returns at most max rows per request, here two
    fake.max_rows = 2
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    partners = add_people(fake, 5)
    for partner in reversed(partners):
        fake.insert("matches", {"user1_id": min(alice.id, partner), "user2_id": max(alice.id, partner)})
    assert listed(api, alice) == ["user0", "user1", "user2", "user3", "user4"]


def test_matches_saved_by_older_versions_do_not_break_the_list(api, fake, alice, bob, carol):
    # The schema allows a match without a partner and the same pair stored both
    # ways. Older versions made a self-match when someone liked their own profile.
    fake.insert("matches", {"user1_id": alice.id, "user2_id": None})
    fake.insert("matches", {"user1_id": alice.id, "user2_id": bob.id})
    fake.insert("matches", {"user1_id": bob.id, "user2_id": alice.id})
    fake.insert("matches", {"user1_id": None, "user2_id": alice.id})
    fake.insert("matches", {"user1_id": alice.id, "user2_id": alice.id})
    assert listed(api, alice) == ["bob"]
    assert listed(api, carol) is None


def matches_list(api, user):
    response = api.get("/api/matches", headers=user.headers)
    assert response.status_code == 200
    return response.json()["matches"]


def add_match(fake, user, other, matched_at=None):
    row = {"user1_id": min(user.id, other.id), "user2_id": max(user.id, other.id)}
    if matched_at is not None:
        row["created_at"] = matched_at
    return fake.insert("matches", row)


def add_message(fake, sender, receiver, content, sent_at=None):
    row = {"sender_id": sender.id, "receiver_id": receiver.id, "content": content}
    if sent_at is not None:
        row["sent_at"] = sent_at
    return fake.insert("messages", row)


def test_matches_list_shows_the_last_message_of_each_conversation(api, fake, alice, bob, carol):
    dan = fake.add_user("dan@example.com", "dan")
    for other in (bob, carol, dan):
        assert swipe(api, alice, other.id, "like").status_code == 200
        assert swipe(api, other, alice.id, "like").status_code == 200
    assert send(api, alice, "bob", "Hi Bob").status_code == 200
    assert send(api, bob, "alice", "  Hello Alice!\n\nGuitar on   Friday?  ").status_code == 200
    assert send(api, alice, "dan", "See you at the library").status_code == 200
    times = {row["user1_id"] if row["user1_id"] != alice.id else row["user2_id"]: row["created_at"]
             for row in fake.rows("matches")}
    [hello] = fake.rows("messages", sender_id=bob.id)
    [library] = fake.rows("messages", receiver_id=dan.id)

    response = api.get("/api/matches", headers=alice.headers).json()
    # The usernames come newest match first, as before
    assert response["usernames"] == ["dan", "carol", "bob"]
    # The matches come most recent conversation first, with the last message
    # on one line, and a match without messages counts from when it was made
    assert response["matches"] == [
        {"username": "dan", "matched_at": times[dan.id], "last_message": {
            "id": library["id"], "preview": "See you at the library", "sent_at": library["sent_at"], "you": 1}},
        {"username": "bob", "matched_at": times[bob.id], "last_message": {
            "id": hello["id"], "preview": "Hello Alice! Guitar on Friday?", "sent_at": hello["sent_at"], "you": 0}},
        {"username": "carol", "matched_at": times[carol.id], "last_message": None},
    ]
    # For Bob the last message is the one he sent
    assert matches_list(api, bob) == [{"username": "alice", "matched_at": times[bob.id], "last_message": {
        "id": hello["id"], "preview": "Hello Alice! Guitar on Friday?", "sent_at": hello["sent_at"], "you": 1}}]


def test_a_new_message_brings_its_conversation_to_the_top(api, fake, alice, bob, carol):
    dan = fake.add_user("dan@example.com", "dan")
    for other in (bob, carol, dan):
        add_match(fake, alice, other)
    add_message(fake, alice, carol, "First")
    assert [match["username"] for match in matches_list(api, alice)] == ["carol", "dan", "bob"]
    add_message(fake, bob, alice, "Are you free tomorrow?")
    assert [match["username"] for match in matches_list(api, alice)] == ["bob", "carol", "dan"]
    # A match made after the last message comes before it
    eve = fake.add_user("eve@example.com", "eve")
    add_match(fake, alice, eve)
    assert [match["username"] for match in matches_list(api, alice)] == ["eve", "bob", "carol", "dan"]


def test_a_match_made_again_shows_its_last_message_and_counts_from_when_it_was_made(api, fake, alice, bob, carol):
    # Bob and Alice wrote to each other before their match ended, and the
    # match was made again in the dashboard after Carol's last message
    add_match(fake, alice, carol, "2026-03-01T08:00:00+00:00")
    add_message(fake, bob, alice, "See you", "2026-02-01T09:00:00+00:00")
    add_message(fake, carol, alice, "Good morning", "2026-03-01T09:00:00+00:00")
    add_match(fake, alice, bob, "2026-03-01T10:00:00+00:00")
    assert [(match["username"], match["last_message"]["preview"]) for match in matches_list(api, alice)] == [
        ("bob", "See you"), ("carol", "Good morning")]


def test_conversations_are_ordered_by_time_whatever_the_offset(api, fake, alice, bob, carol):
    dan = fake.add_user("dan@example.com", "dan")
    eve = fake.add_user("eve@example.com", "eve")
    for other in (bob, carol, dan, eve):
        add_match(fake, alice, other, "2026-03-01T10:00:00+00:00")
    # 11:30 in India is 06:00 UTC, before the matches. 09:00 in New York is
    # 14:00 UTC, and the time with microseconds is a little later.
    add_message(fake, bob, alice, "Early", "2026-03-01T11:30:00+05:30")
    add_message(fake, carol, alice, "Late", "2026-03-01T09:00:00-05:00")
    add_message(fake, dan, alice, "Later", "2026-03-01T14:00:00.000001+00:00")
    # Bob's message is older than his match, so the match time counts, the
    # same as for Eve, who has no messages. Among equal times the newest match
    # comes first.
    assert [match["username"] for match in matches_list(api, alice)] == ["dan", "carol", "eve", "bob"]


def test_matches_without_a_time_come_last(api, fake, alice, bob, carol):
    dan = fake.add_user("dan@example.com", "dan")
    eve = fake.add_user("eve@example.com", "eve")
    add_match(fake, alice, bob, "2026-03-01T10:00:00+00:00")
    # A match saved by hand without a time, and others whose times Python
    # cannot read, count as older than any match with a time
    for other in (carol, dan, eve):
        fake.update("matches", {"created_at": None}, id=add_match(fake, alice, other)["id"])
    add_message(fake, dan, alice, "From the far future", "infinity")
    add_message(fake, eve, alice, "From long ago", "-infinity")
    entries = matches_list(api, alice)
    assert [match["username"] for match in entries] == ["bob", "eve", "dan", "carol"]
    assert [match["last_message"]["preview"] for match in entries[1:3]] == ["From long ago", "From the far future"]


@pytest.mark.parametrize("content, preview", [
    ("Short", "Short"),
    ("  Two\n\nlines\tand\u00a0spaces\u2028 ", "Two lines and spaces"),
    ("x" * 100, "x" * 100),
    ("x" * 101, "x" * 100 + "\u2026"),
    # The cut comes at the last space that keeps at least half
    (" ".join(["word"] * 40), " ".join(["word"] * 20) + "\u2026"),
    ("a" * 100 + " " + "b" * 50, "a" * 100 + "\u2026"),
    ("a" * 60 + " " + "b" * 39 + " " + "c" * 10, "a" * 60 + " " + "b" * 39 + "\u2026"),
    ("a" * 50 + " " + "b" * 60, "a" * 50 + "\u2026"),
    ("a" * 49 + " " + "b" * 60, "a" * 49 + " " + "b" * 50 + "\u2026"),
    ("Link: https://example.com/" + "a" * 200, "Link: https://example.com/" + "a" * 74 + "\u2026"),
    # A cut never shows a part of an accented letter, an emoji or a flag
    ("x" * 99 + "e\u0301" + "x" * 10, "x" * 99 + "\u2026"),
    ("x" * 99 + "\U0001f44d\U0001f3fd" + "x" * 10, "x" * 99 + "\u2026"),
    ("x" * 97 + "\U0001f468\u200d\U0001f469\u200d\U0001f467" + "x" * 10, "x" * 97 + "\u2026"),
    ("x" * 97 + "\U0001f1ec\U0001f1e7" * 5, "x" * 97 + "\U0001f1ec\U0001f1e7\u2026"),
    ("x" * 98 + "\U0001f1ec\U0001f1e7" * 5, "x" * 98 + "\U0001f1ec\U0001f1e7\u2026"),
])
def test_the_preview_is_one_line_of_at_most_100_characters(api, fake, alice, bob, content, preview):
    add_match(fake, alice, bob)
    add_message(fake, bob, alice, content)
    [entry] = matches_list(api, alice)
    assert entry["last_message"]["preview"] == preview


def test_a_message_of_the_greatest_length_gets_a_short_preview(api, fake, alice, bob):
    add_match(fake, alice, bob)
    content = ("Hello there " * 200)[:main.MAX_MESSAGE_LENGTH]
    assert send(api, bob, "alice", content).status_code == 200
    [entry] = matches_list(api, alice)
    # The ninth "Hello" would end after 101 characters
    assert entry["last_message"]["preview"] == ("Hello there " * 8).strip() + "\u2026"


def test_matches_list_reads_the_last_messages_of_hundreds_of_conversations(api, fake, alice, monkeypatch):
    # The ids of the last messages go into the URL of a request, and an id can
    # have 19 digits, so they are read 200 at a time to stay under the 16 KB limit
    reads = []
    answer = fake._rest

    def record_reads(request, table_name):
        if table_name == "messages":
            reads.append(request.url.params["id"])
        return answer(request, table_name)

    monkeypatch.setattr(fake, "_rest", record_reads)
    partners = add_people(fake, 450)
    for number, partner in enumerate(partners):
        fake.insert("matches", {"user1_id": min(alice.id, partner), "user2_id": max(alice.id, partner)})
        fake.insert("messages", {"sender_id": partner, "receiver_id": alice.id, "content": f"Message {number}"})
    entries = matches_list(api, alice)
    assert [entry["username"] for entry in entries] == [f"user{number}" for number in range(449, -1, -1)]
    assert [entry["last_message"]["preview"] for entry in entries] == [
        f"Message {number}" for number in range(449, -1, -1)]
    assert [len(ids.removeprefix("in.(").split(",")) for ids in reads] == [200, 200, 50]


def test_matches_list_reads_every_last_message_when_reads_return_few_rows(api, fake, alice, monkeypatch):
    fake.max_rows = 2
    monkeypatch.setattr(database, "PAGE_SIZE", 2)
    partners = add_people(fake, 5)
    for number, partner in enumerate(partners):
        fake.insert("matches", {"user1_id": min(alice.id, partner), "user2_id": max(alice.id, partner)})
        fake.insert("messages", {"sender_id": alice.id, "receiver_id": partner, "content": f"To {number}"})
    entries = matches_list(api, alice)
    assert [(entry["username"], entry["last_message"]["preview"]) for entry in entries] == [
        (f"user{number}", f"To {number}") for number in range(4, -1, -1)]


def test_the_last_message_is_only_ever_one_between_the_two(api, fake, alice, bob, carol):
    bob_match = add_match(fake, alice, bob)
    carol_match = add_match(fake, alice, carol)
    add_message(fake, alice, bob, "For Bob")
    for_carol = add_message(fake, alice, carol, "For Carol")
    # Data changed by hand can name a message from another conversation, or
    # one that no longer exists. Neither is shown.
    fake.update("matches", {"last_message_id": for_carol["id"]}, id=bob_match["id"])
    fake.update("matches", {"last_message_id": for_carol["id"] + 1}, id=carol_match["id"])
    assert matches_list(api, alice) == [
        {"username": "carol", "matched_at": carol_match["created_at"], "last_message": None},
        {"username": "bob", "matched_at": bob_match["created_at"], "last_message": None},
    ]


@pytest.mark.parametrize("newer_row", ["none", "older message"])
def test_a_pair_stored_both_ways_shows_its_newest_message_once(api, fake, alice, bob, newer_row):
    fake.insert("matches", {"user1_id": alice.id, "user2_id": bob.id})
    fake.insert("matches", {"user1_id": bob.id, "user2_id": alice.id})
    hello = add_message(fake, alice, bob, "Hi")
    answer = add_message(fake, bob, alice, "Hello")
    # The triggers give both rows of the pair the newest message, but data
    # changed by hand can leave the newer row with none or an older one
    fake.update("matches", {"last_message_id": None if newer_row == "none" else hello["id"]}, user1_id=bob.id)
    [entry] = matches_list(api, alice)
    assert entry["last_message"]["id"] == answer["id"]


def test_a_database_without_the_last_message_column_still_lists_matches(api, fake, alice, bob, carol, monkeypatch):
    # A project set up with an older schema.sql has neither the column nor its
    # triggers until it runs the upgrade
    old_matches = dataclasses.replace(fake_supabase.SCHEMA["matches"], columns={
        name: kind for name, kind in fake_supabase.SCHEMA["matches"].columns.items() if name != "last_message_id"})
    monkeypatch.setitem(fake_supabase.SCHEMA, "matches", old_matches)
    for other in (bob, carol):
        assert swipe(api, alice, other.id, "like").status_code == 200
        assert swipe(api, other, alice.id, "like").status_code == 200
    assert send(api, bob, "alice", "Hi").status_code == 200
    assert all("last_message_id" not in row for row in fake.rows("matches"))

    response = api.get("/api/matches", headers=alice.headers).json()
    times = {match["username"]: match["matched_at"] for match in response["matches"]}
    assert response == {"usernames": ["carol", "bob"], "matches": [
        {"username": "carol", "matched_at": times["carol"]}, {"username": "bob", "matched_at": times["bob"]}]}
    assert times["carol"] > times["bob"]


def test_other_errors_reading_matches_are_not_taken_for_an_older_database(fake, alice, bob, monkeypatch):
    add_match(fake, alice, bob)
    reads = []
    answer = fake._rest

    def refuse_matches(request, table_name):
        if table_name == "matches":
            reads.append(request.url.params["select"])
            raise PostgrestError(400, "42501", "permission denied for table matches")
        return answer(request, table_name)

    monkeypatch.setattr(fake, "_rest", refuse_matches)
    with pytest.raises(APIError) as caught:
        TestClient(main.app).get("/api/matches", headers=alice.headers)
    assert caught.value.code == "42501"
    assert reads == ["id,user1_id,user2_id,created_at,last_message_id"]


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
    assert listed(api, alice) == ["carol"]
    assert listed(api, bob) is None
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
    assert listed(api, alice) is None
    assert listed(api, bob) == ["carol"]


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
