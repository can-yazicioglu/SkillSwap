"""Reading and saving your own profile and skill lists."""
import asyncio
import json
import re
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from backend.database import get_profile, save_profile


def save(api, user, **body):
    return api.post("/api/profile", headers=user.headers, json=body)


def skill_lists(api, user):
    profile = api.get("/api/profile", headers=user.headers).json()
    return profile["teach_skills"], profile["learn_skills"]


def database_request(request):
    """What a request to the database does, such as "POST skills"."""
    return f"{request.method} {request.url.path.removeprefix('/rest/v1/')}"


def record_requests(fake):
    """Returns a list that gets each request to the database from now on."""
    requests = []

    def record(request):
        if request.url.path.startswith("/rest/v1/"):
            requests.append(database_request(request))

    fake.before_answer = record
    return requests


def save_raw(api, user, body):
    """Sends the body as written, since httpx cannot encode an unpaired surrogate itself."""
    return api.post("/api/profile", headers={**user.headers, "Content-Type": "application/json"}, content=body)


def test_new_profile_starts_empty(api, alice):
    assert api.get("/api/profile", headers=alice.headers).json() == {
        "username": "alice",
        "bio": "",
        "teach_skills": [],
        "learn_skills": [],
        "email": "alice@example.com",
    }


def test_saving_replaces_the_bio_and_both_skill_lists(api, fake, alice):
    assert save(api, alice, bio="Hi", teach_skills=["Python", "SQL"], learn_skills=["Guitar"]).json() == {
        "success": True}
    assert save(api, alice, bio="Hello", teach_skills=["Go"], learn_skills=[]).status_code == 200

    profile = api.get("/api/profile", headers=alice.headers).json()
    assert (profile["bio"], profile["teach_skills"], profile["learn_skills"]) == ("Hello", ["Go"], [])
    assert len(fake.rows("user_skills", user_id=alice.id)) == 1


def test_a_save_without_fields_clears_the_bio_and_skills(api, alice):
    save(api, alice, bio="Hi", teach_skills=["Python"], learn_skills=["Guitar"])
    assert save(api, alice).status_code == 200
    profile = api.get("/api/profile", headers=alice.headers).json()
    assert (profile["bio"], profile["teach_skills"], profile["learn_skills"]) == ("", [], [])


def test_a_skill_is_stored_once_and_shared(api, fake, alice, bob):
    save(api, alice, teach_skills=["Python"], learn_skills=["Spanish"])
    save(api, bob, teach_skills=["Spanish"], learn_skills=["Python"])
    assert sorted(row["name"] for row in fake.rows("skills")) == ["Python", "Spanish"]
    assert api.get("/api/profile", headers=bob.headers).json()["learn_skills"] == ["Python"]


def test_a_new_skill_that_someone_adds_at_the_same_moment_is_shared(api, fake, alice):
    # Two people add the same new skill at once. Both look it up and find
    # nothing, so one of them finds the name taken when adding it.
    def add_go_first(request):
        if request.method == "POST" and request.url.path == "/rest/v1/skills" and not fake.rows("skills", name="Go"):
            fake.insert("skills", {"name": "Go"})

    fake.before_answer = add_go_first
    assert save(api, alice, teach_skills=["Go"]).status_code == 200
    assert api.get("/api/profile", headers=alice.headers).json()["teach_skills"] == ["Go"]
    assert len(fake.rows("skills", name="Go")) == 1


def test_two_saves_of_one_profile_run_one_after_the_other(api, fake, run_async, alice):
    # A double click on Save sends the profile twice. A save that started while
    # the other was halfway could mix up the two skill lists.
    first_save_halfway = threading.Event()
    go_on = threading.Event()

    def hold_the_first_save(request):
        if request.method == "DELETE" and not first_save_halfway.is_set():
            first_save_halfway.set()
            go_on.wait(5)

    fake.before_answer = hold_the_first_save

    async def two_saves(client):
        first = asyncio.create_task(client.post("/api/profile", headers=alice.headers,
                                                json={"bio": "first", "teach_skills": ["Go"]}))
        assert await asyncio.to_thread(first_save_halfway.wait, 5)
        second = asyncio.create_task(client.post("/api/profile", headers=alice.headers,
                                                 json={"bio": "second", "teach_skills": ["Rust"]}))
        # The second save may run for half a second while the first one is held
        finished_early, _ = await asyncio.wait({second}, timeout=0.5)
        go_on.set()
        return await first, await second, bool(finished_early)

    first, second, second_finished_early = run_async(two_saves)
    assert (first.status_code, second.status_code) == (200, 200)
    assert not second_finished_early
    profile = api.get("/api/profile", headers=alice.headers).json()
    assert (profile["bio"], profile["teach_skills"]) == ("second", ["Rust"])
    assert len(fake.rows("user_skills", user_id=alice.id)) == 1


@pytest.mark.parametrize("lost", ["the request", "the answer"])
@pytest.mark.parametrize("step", ["GET user_skills", "GET skills", "POST skills", "POST user_skills",
                                  "DELETE user_skills"])
def test_a_save_that_fails_part_way_takes_no_skill_away(fake, monkeypatch, alice, step, lost):
    # Supabase can time out or the server can stop at any step of a save
    api = TestClient(main.app, raise_server_exceptions=False)
    save(api, alice, bio="Hi", teach_skills=["Python", "SQL"], learn_skills=["Guitar"])
    answer = fake._answer
    failing = True

    def time_out(request):
        if not failing or database_request(request) != step:
            return answer(request)
        if lost == "the answer":
            answer(request)
        raise httpx.ReadTimeout("The read operation timed out", request=request)

    monkeypatch.setattr(fake, "_answer", time_out)
    change = {"teach_skills": ["SQL", "Go"], "learn_skills": ["Piano"]}
    assert save(api, alice, bio="Hello", **change).status_code == 500
    failing = False
    teach, learn = skill_lists(api, alice)
    if (step, lost) == ("DELETE user_skills", "the answer"):
        assert (teach, learn) == (["SQL", "Go"], ["Piano"])
    elif step == "DELETE user_skills" or (step, lost) == ("POST user_skills", "the answer"):
        # The new links are there and the old ones are too, with each name once
        assert (teach, learn) == (["Python", "SQL", "Go"], ["Guitar", "Piano"])
    else:
        assert (teach, learn) == (["Python", "SQL"], ["Guitar"])

    # Saving again leaves nothing of the failed save behind
    assert save(api, alice, bio="Hello", **change).status_code == 200
    assert skill_lists(api, alice) == (["SQL", "Go"], ["Piano"])
    assert len(fake.rows("user_skills", user_id=alice.id)) == 3


def test_nobody_sees_a_list_with_skills_missing_during_a_save(api, fake, alice):
    old = {"Python", "SQL", "Guitar"}
    new = {"SQL", "Go", "Piano"}
    save(api, alice, teach_skills=["Python", "SQL"], learn_skills=["Guitar"])
    seen = []

    def look(request):
        # Someone else reads the profile before each step of the save
        fake.before_answer = None
        profile = get_profile(alice.id)
        seen.append({*profile["teach_skills"], *profile["learn_skills"]})
        fake.before_answer = look

    fake.before_answer = look
    assert save(api, alice, teach_skills=["SQL", "Go"], learn_skills=["Piano"]).status_code == 200
    fake.before_answer = None
    assert seen[0] == old
    assert all(old <= skills or new <= skills for skills in seen), seen
    assert skill_lists(api, alice) == (["SQL", "Go"], ["Piano"])


def test_skills_that_another_server_process_saves_later_stay(api, fake, alice):
    # Two server processes save the same profile at once. The other one adds
    # its links after this one did, and then deletes the ones before its own.
    save(api, alice, teach_skills=["Python"])

    def add_rust(request):
        if database_request(request) == "DELETE user_skills" and not fake.rows("skills", name="Rust"):
            rust = fake.insert("skills", {"name": "Rust"})
            fake.insert("user_skills", {"user_id": alice.id, "skill_id": rust["id"], "type": "teach"})

    fake.before_answer = add_rust
    assert save(api, alice, teach_skills=["Go"]).status_code == 200
    assert skill_lists(api, alice)[0] == ["Go", "Rust"]


def test_a_save_takes_a_few_requests_for_any_number_of_skills(api, fake, alice, bob):
    teach, learn = [f"Teach {number}" for number in range(5)], [f"Learn {number}" for number in range(5)]
    requests = record_requests(fake)
    save(api, alice, teach_skills=teach, learn_skills=learn)
    assert requests == ["PATCH profiles", "GET user_skills", "GET skills", "POST skills", "POST user_skills",
                        "DELETE user_skills"]
    # Bob names skills that are there already
    requests.clear()
    save(api, bob, teach_skills=learn, learn_skills=teach)
    assert requests == ["PATCH profiles", "GET user_skills", "GET skills", "POST user_skills", "DELETE user_skills"]
    # The skills he keeps are not looked up again
    requests.clear()
    save(api, bob, teach_skills=learn[1:], learn_skills=[])
    assert requests == ["PATCH profiles", "GET user_skills", "POST user_skills", "DELETE user_skills"]
    assert skill_lists(api, bob) == (learn[1:], [])
    # The largest profile, with names that take the most room in a URL
    names = [chr(0x1F600 + number) * main.MAX_SKILL_LENGTH for number in range(2 * main.MAX_SKILLS)]
    requests.clear()
    save(api, bob, teach_skills=names[:main.MAX_SKILLS], learn_skills=names[main.MAX_SKILLS:])
    assert requests.count("GET skills") == 10
    assert len(requests) == 15


def test_saving_the_same_skills_again_leaves_their_links_alone(api, fake, alice):
    save(api, alice, bio="Hi", teach_skills=["Python", "SQL"], learn_skills=["Python"])
    links = fake.rows("user_skills")
    requests = record_requests(fake)
    assert save(api, alice, bio="Hello", teach_skills=["Python", "SQL"], learn_skills=["Python"]).status_code == 200
    assert requests == ["PATCH profiles", "GET user_skills"]
    assert fake.rows("user_skills") == links
    assert api.get("/api/profile", headers=alice.headers).json()["bio"] == "Hello"
    # Another order is a change, and so is a move to the other list
    save(api, alice, teach_skills=["SQL", "Python"], learn_skills=["Python"])
    assert skill_lists(api, alice) == (["SQL", "Python"], ["Python"])
    save(api, alice, teach_skills=["SQL"], learn_skills=["Python"])
    save(api, alice, teach_skills=[], learn_skills=["SQL", "Python"])
    assert skill_lists(api, alice) == ([], ["SQL", "Python"])


def test_new_skills_are_added_in_the_same_order_by_every_save(api, fake, alice):
    # PostgreSQL ends one of two saves that add the same skills at the same
    # moment in another order, since each could wait for the other
    added = []

    def record(request):
        if database_request(request) == "POST skills":
            added.append([skill["name"] for skill in json.loads(request.content)])

    fake.before_answer = record
    save(api, alice, teach_skills=["Zumba", "Chess", "Art"], learn_skills=["Dance", "Chess"])
    assert added == [["Art", "Chess", "Dance", "Zumba"]]
    assert skill_lists(api, alice) == (["Zumba", "Chess", "Art"], ["Dance", "Chess"])


def test_skills_come_in_the_order_they_were_saved_in(api, fake, alice, bob):
    # PostgreSQL gives rows in any order unless a query asks for one, and it
    # puts new rows where deleted ones were
    save(api, alice, teach_skills=["Python", "Art", "SQL"], learn_skills=["Yoga", "Chess"])
    fake.tables["user_skills"].reverse()
    assert skill_lists(api, alice) == (["Python", "Art", "SQL"], ["Yoga", "Chess"])
    card = api.get("/api/swipe", headers=bob.headers).json()
    assert (card["teach_skills"], card["learn_skills"]) == (["Python", "Art", "SQL"], ["Yoga", "Chess"])


def test_a_skill_that_is_linked_twice_is_shown_once(api, fake, alice, bob):
    # Older versions of the API could save such links
    save(api, alice, teach_skills=["Python", "SQL"], learn_skills=["Python"])
    python = fake.rows("skills", name="Python")[0]["id"]
    fake.insert("user_skills", {"user_id": alice.id, "skill_id": python, "type": "teach"})
    assert skill_lists(api, alice) == (["Python", "SQL"], ["Python"])
    assert api.get("/api/swipe", headers=bob.headers).json()["teach_skills"] == ["Python", "SQL"]
    # The next save tidies up
    save(api, alice, teach_skills=["Python", "SQL"], learn_skills=["Python"])
    assert len(fake.rows("user_skills", user_id=alice.id)) == 3


def test_skill_names_can_have_any_characters(api, fake, alice, bob):
    # These mean something in a URL or in a list of values in a filter
    names = ['say "hi"', '"Go"', "a,b", "C:\\new", "(1+1)", "R&B", "50% off?", "C#", "null", "{x}", "a\x07b", "日本"]
    assert save(api, alice, teach_skills=names, learn_skills=names[::-1]).status_code == 200
    # They are all found again for Bob
    assert save(api, bob, teach_skills=names[::-1], learn_skills=names).status_code == 200
    assert skill_lists(api, alice) == (names, names[::-1])
    assert skill_lists(api, bob) == (names[::-1], names)
    assert len(fake.rows("skills")) == len(names)


def test_a_link_without_a_skill_is_left_out(api, fake, alice):
    # The schema allows one, though the API never saves it
    save(api, alice, teach_skills=["Python"], learn_skills=["Go"])
    fake.insert("user_skills", {"user_id": alice.id, "skill_id": None, "type": "teach"})
    profile = api.get("/api/profile", headers=alice.headers).json()
    assert (profile["teach_skills"], profile["learn_skills"]) == (["Python"], ["Go"])


def test_skill_names_lose_extra_spaces_and_blank_or_repeated_ones_are_dropped(api, fake, alice):
    save(api, alice, teach_skills=[" Python ", "Python", "", "  "], learn_skills=["Go", "Go ", " Bass \u00a0Guitar"])
    profile = api.get("/api/profile", headers=alice.headers).json()
    assert (profile["teach_skills"], profile["learn_skills"]) == (["Python"], ["Go", "Bass Guitar"])
    assert sorted(row["name"] for row in fake.rows("skills")) == ["Bass Guitar", "Go", "Python"]


def test_a_skill_in_another_spelling_is_a_repeat_in_one_list(api, fake, alice, bob):
    # Names that differ only in capitals and spaces are one skill for the swipe
    # queue, so a list keeps the first of them
    save(api, alice, teach_skills=["Guitar", "guitar", " GUITAR ", "Bass  Guitar", "bass guitar"],
         learn_skills=["guitar", "Guitar"])
    assert skill_lists(api, alice) == (["Guitar", "Bass Guitar"], ["guitar"])
    # Everyone's list shows the spelling that they wrote
    save(api, bob, teach_skills=["GUITAR"])
    assert skill_lists(api, bob) == (["GUITAR"], [])
    assert sorted(row["name"] for row in fake.rows("skills")) == ["Bass Guitar", "GUITAR", "Guitar", "guitar"]


def test_skill_names_have_a_length_limit(api, alice):
    longest = "x" * main.MAX_SKILL_LENGTH
    assert save(api, alice, teach_skills=[f" {longest} "]).status_code == 200
    response = save(api, alice, learn_skills=[longest + "x"])
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "A skill name can have at most 100 characters"
    assert api.get("/api/profile", headers=alice.headers).json()["teach_skills"] == [longest]


def test_the_profile_page_stops_skill_names_at_the_same_length(api):
    page = api.get("/profile-setup").text
    for input_id in ("teach-skill-input", "learn-skill-input"):
        assert re.search(rf'id="{input_id}"[^>]* maxlength="{main.MAX_SKILL_LENGTH}"', page), input_id


def test_a_bio_has_a_length_limit(api, alice):
    longest = "x" * main.MAX_BIO_LENGTH
    assert save(api, alice, bio=longest).status_code == 200
    response = save(api, alice, bio=longest + "x")
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "A bio can have at most 1,000 characters"
    assert api.get("/api/profile", headers=alice.headers).json()["bio"] == longest

    # Characters count, not bytes
    emoji = "\N{GRINNING FACE}" * main.MAX_BIO_LENGTH
    assert save(api, alice, bio=emoji).status_code == 200
    assert api.get("/api/profile", headers=alice.headers).json()["bio"] == emoji


@pytest.mark.parametrize("field, kind", [("teach_skills", "teach"), ("learn_skills", "learn")])
def test_each_skill_list_has_a_limit(api, fake, alice, field, kind):
    names = [f"Skill {number}" for number in range(main.MAX_SKILLS)]
    # Repeated and blank names are dropped, so they do not count
    assert save(api, alice, **{field: [*names, " Skill 0 ", "Skill 1", "SKILL  2", "", "  "]}).status_code == 200
    response = save(api, alice, **{field: [*names, "One more"]})
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == f"You can list at most 50 skills to {kind}"
    assert api.get("/api/profile", headers=alice.headers).json()[field] == names


def test_the_profile_page_checks_the_same_limits(api):
    script = api.get("/static/profile-setup.js").text
    assert f"const MAX_BIO_LENGTH = {main.MAX_BIO_LENGTH};" in script
    assert f"const MAX_SKILLS = {main.MAX_SKILLS};" in script


def test_a_skill_list_as_long_as_a_request_body_allows_is_refused_unsaved(api, fake, alice):
    # Such a list once took the server many seconds to check, and every other
    # request waited meanwhile
    names = [str(number) for number in range(28_000)]
    body = json.dumps({"teach_skills": names}).encode()
    assert main.MAX_BODY_SIZE - 32_000 < len(body) <= main.MAX_BODY_SIZE
    response = save_raw(api, alice, body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "You can list at most 50 skills to teach"
    assert fake.rows("skills") == []


def test_the_largest_profile_fits_in_a_request_body(api, alice):
    # Every character is sent as an escaped pair of surrogates, the longest way
    # that JSON can write a character
    profile = {"bio": "\N{GRINNING FACE}" * main.MAX_BIO_LENGTH,
               "teach_skills": [chr(0x1F600 + number) * main.MAX_SKILL_LENGTH for number in range(main.MAX_SKILLS)],
               "learn_skills": [chr(0x1F680 + number) * main.MAX_SKILL_LENGTH for number in range(main.MAX_SKILLS)]}
    body = json.dumps(profile).encode()
    assert len(body) <= main.MAX_BODY_SIZE
    assert save_raw(api, alice, body).status_code == 200
    saved = api.get("/api/profile", headers=alice.headers).json()
    assert {field: saved[field] for field in profile} == profile


def test_profiles_saved_before_the_limits_still_load(api, alice, bob):
    bio = "x" * (main.MAX_BIO_LENGTH * 5)
    names = [f"Skill {number}" for number in range(main.MAX_SKILLS + 10)]
    save_profile(bob.id, bio, teach_skills=names, learn_skills=names[::-1])
    profile = api.get("/api/profile", headers=bob.headers).json()
    assert (profile["bio"], profile["teach_skills"], profile["learn_skills"]) == (bio, names, names[::-1])
    card = api.get("/api/swipe", headers=alice.headers).json()
    assert (card["username"], card["bio"], card["teach_skills"]) == ("bob", bio, names)


def test_a_skill_can_be_both_taught_and_learned(api, alice):
    save(api, alice, teach_skills=["Chess"], learn_skills=["Chess"])
    profile = api.get("/api/profile", headers=alice.headers).json()
    assert (profile["teach_skills"], profile["learn_skills"]) == (["Chess"], ["Chess"])


@pytest.mark.parametrize("body", [
    {"teach_skills": "Python"},
    {"learn_skills": ["Python", 3]},
    {"bio": ["not", "text"]},
])
def test_profile_fields_must_have_the_right_types(api, fake, alice, body):
    response = save(api, alice, **body)
    assert response.status_code == 422
    assert fake.rows("skills") == []
    assert fake.rows("user_skills") == []


@pytest.mark.parametrize("body, message", [
    ('{"bio": "a\\u0000b"}', "Text cannot contain NUL characters"),
    ('{"bio": "\\ud800"}', "Text must be valid Unicode"),
    ('{"teach_skills": ["Python", "Go\\u0000"]}', "Text cannot contain NUL characters"),
    ('{"learn_skills": ["\\udfff"]}', "Text must be valid Unicode"),
])
def test_text_that_postgresql_cannot_store_is_refused(api, fake, alice, body, message):
    response = save_raw(api, alice, body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == message
    assert fake.rows("profiles", id=alice.id)[0]["bio"] == ""
    assert fake.rows("skills") == []


def test_account_without_a_profile_row_is_not_found(api, fake):
    user = fake.add_user("old@example.com", with_profile=False)
    response = api.get("/api/profile", headers=user.headers)
    assert response.status_code == 404
    assert response.json() == {"detail": "Profile not found"}


def test_saving_without_a_profile_row_is_not_found_and_saves_nothing(api, fake):
    user = fake.add_user("old@example.com", with_profile=False)
    response = save(api, user, bio="Hi", teach_skills=["Python"], learn_skills=["Go"])
    assert response.status_code == 404
    assert response.json() == {"detail": "Profile not found"}
    assert fake.rows("skills") == []
    assert fake.rows("user_skills") == []
