"""Reading and saving your own profile and skill lists."""
import re

import pytest

import main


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
