"""Reading and saving your own profile and skill lists."""
import asyncio
import json
import re
import threading

import pytest

import main
from backend.database import save_profile


def save(api, user, **body):
    return api.post("/api/profile", headers=user.headers, json=body)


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


def test_a_link_without_a_skill_is_left_out(api, fake, alice):
    # The schema allows one, though the API never saves it
    save(api, alice, teach_skills=["Python"], learn_skills=["Go"])
    fake.insert("user_skills", {"user_id": alice.id, "skill_id": None, "type": "teach"})
    profile = api.get("/api/profile", headers=alice.headers).json()
    assert (profile["teach_skills"], profile["learn_skills"]) == (["Python"], ["Go"])


def test_skill_names_are_trimmed_and_blank_or_repeated_ones_dropped(api, fake, alice):
    save(api, alice, teach_skills=[" Python ", "Python", "", "  "], learn_skills=["Go", "Go "])
    profile = api.get("/api/profile", headers=alice.headers).json()
    assert (profile["teach_skills"], profile["learn_skills"]) == (["Python"], ["Go"])
    assert sorted(row["name"] for row in fake.rows("skills")) == ["Go", "Python"]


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
    assert save(api, alice, **{field: [*names, " Skill 0 ", "Skill 1", "", "  "]}).status_code == 200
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
