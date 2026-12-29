"""Skill suggestions for what someone is typing, through the API."""
import pytest
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

import fake_supabase
import main
from backend.database import MAX_SUGGESTIONS
from fake_supabase import PostgrestError

# What people teach and what they want to learn. Erin has two spellings of a
# skill in each list and a name of 101 characters, which only older versions of
# the API could save.
LISTS = {
    "alice": (["Guitar", "Ukulele"], ["Python"]),
    "bob": (["guitar", "Python"], ["JavaScript", "Bass Guitar"]),
    "carol": (["Guitar", "C++", "Piano"], ["guitar", "Typescript", "Double  Bass"]),
    "dave": (["Guitar", "100% cotton_knitting", "Contrabass"], ["python", "Gardening"]),
    "erin": (["Bass Guitar", "Scriptwriting", "Piano", "piano", "Gymnastics"],
             ["PYTHON", "python", "Gym", "x" * 101]),
}
# The suggestions that alice gets for a skill to teach or to learn and what she
# has typed, each with the number of people who teach the skill and who want to
# learn it. The schema tests expect the same from the function in schema.sql.
SUGGESTIONS = {
    # Carol teaches the skill and wants to learn it. Alice's own list does not
    # count. Two spellings are equally common, and the older one is shown.
    ("learn", "guitar"): [("Guitar", 3, 1), ("Bass Guitar", 1, 1)],
    # What more people teach comes first for a skill to learn, and what more
    # people want to learn for a skill to teach. The spelling in most lists is
    # shown, and erin counts once for each skill.
    ("learn", "p"): [("Piano", 2, 0), ("python", 1, 2)],
    ("teach", "p"): [("python", 1, 2), ("Piano", 2, 0)],
    # Then what is in more lists, and then alphabetical order
    ("learn", "g"): [("Guitar", 3, 1), ("Gymnastics", 1, 0), ("Gardening", 0, 1), ("Gym", 0, 1), ("Bass Guitar", 1, 1)],
    ("teach", "g"): [("Guitar", 3, 1), ("Gardening", 0, 1), ("Gym", 0, 1), ("Gymnastics", 1, 0), ("Bass Guitar", 1, 1)],
    # The skill with that name comes before all that
    ("learn", "gym"): [("Gym", 0, 1), ("Gymnastics", 1, 0)],
    # So does the start of the name, then the start of another word and last
    # the middle of a word. Extra spaces go.
    ("learn", "bass"): [("Bass Guitar", 1, 1), ("Double Bass", 0, 1), ("Contrabass", 1, 0)],
    # Capitals and spaces of the text do not matter
    ("learn", "  BASS   g"): [("Bass Guitar", 1, 1)],
    # Three characters can be inside a word, two only at its start
    ("learn", "scr"): [("Scriptwriting", 1, 0), ("JavaScript", 0, 1), ("Typescript", 0, 1)],
    ("learn", "sc"): [("Scriptwriting", 1, 0)],
    # Nothing in the text has a special meaning
    ("learn", "c++"): [("C++", 1, 0)],
    ("learn", "%"): [],
    ("learn", "100%"): [("100% cotton_knitting", 1, 0)],
    ("learn", "n_k"): [("100% cotton_knitting", 1, 0)],
    ("learn", "..."): [],
    # Alice's own skill, a name that is too long to save again and no text
    ("learn", "ukulele"): [],
    ("teach", "xxx"): [],
    ("learn", " "): [],
    ("learn", ""): [],
}


def links():
    """Returns the person, the skill and the kind of every entry in LISTS, in the order in which they are saved."""
    return [(person, skill, kind) for person, lists in LISTS.items()
            for kind, skills in zip(("teach", "learn"), lists) for skill in skills]


def as_rows(suggestions):
    return [{"name": name, "teachers": teachers, "learners": learners} for name, teachers, learners in suggestions]


@pytest.fixture
def people(fake):
    """Everyone in LISTS, by their names"""
    users = {name: fake.add_user(f"{name}@example.com", name) for name in LISTS}
    skill_ids = {}
    for person, skill, kind in links():
        if skill not in skill_ids:
            skill_ids[skill] = fake.insert("skills", {"name": skill})["id"]
        fake.insert("user_skills", {"user_id": users[person].id, "skill_id": skill_ids[skill], "type": kind})
    return users


def suggestions(api, user, text, kind="learn"):
    return api.get("/api/skills", headers=user.headers, params={"search": text, "kind": kind})


@pytest.mark.parametrize("kind, text", SUGGESTIONS)
def test_suggestions_for_a_text(api, people, kind, text):
    response = suggestions(api, people["alice"], text, kind)
    assert response.status_code == 200
    assert response.json() == as_rows(SUGGESTIONS[kind, text])


def test_links_without_a_user_or_a_skill_are_left_out(api, fake, alice, bob):
    # The schema allows them, though the API never saves one
    guitar = fake.insert("skills", {"name": "Guitar"})
    fake.insert("user_skills", {"user_id": None, "skill_id": guitar["id"], "type": "teach"})
    fake.insert("user_skills", {"user_id": bob.id, "skill_id": None, "type": "teach"})
    assert suggestions(api, alice, "gui").json() == []


def test_a_text_gets_at_most_so_many_suggestions(api, fake, alice, bob):
    for number in range(MAX_SUGGESTIONS + 5):
        skill = fake.insert("skills", {"name": f"Skill {number:02}"})
        fake.insert("user_skills", {"user_id": bob.id, "skill_id": skill["id"], "type": "teach"})
    assert [skill["name"] for skill in suggestions(api, alice, "skill").json()] == [
        f"Skill {number:02}" for number in range(MAX_SUGGESTIONS)]


def test_suggestions_need_a_sign_in(api, people):
    query = {"search": "guitar", "kind": "learn"}
    assert api.get("/api/skills", params=query).status_code == 401
    assert api.get("/api/skills", params=query, headers={"Authorization": "Bearer nonsense"}).status_code == 401


def test_the_text_must_be_short_and_storable(api, people):
    alice = people["alice"]
    longest = "\N{GRINNING FACE}" * main.MAX_SKILL_LENGTH
    assert suggestions(api, alice, longest).json() == []
    assert suggestions(api, alice, longest + "x").status_code == 422
    response = suggestions(api, alice, "gui\x00tar")
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "Text cannot contain NUL characters"


@pytest.mark.parametrize("query", [{"kind": "learn"}, {"search": "guitar"}, {"search": "guitar", "kind": "master"}],
                         ids=["no text", "no kind", "unknown kind"])
def test_suggestions_need_a_text_and_one_of_the_two_lists(api, people, query):
    assert api.get("/api/skills", headers=people["alice"].headers, params=query).status_code == 422


def test_a_database_without_the_function_suggests_nothing(api, people, monkeypatch):
    # A project set up with an older schema.sql has none until it runs the upgrade
    monkeypatch.delitem(fake_supabase.FUNCTIONS, "suggest_skills")
    response = suggestions(api, people["alice"], "guitar")
    assert (response.status_code, response.json()) == (200, [])


def test_other_errors_are_not_taken_for_an_older_database(fake, people, monkeypatch):
    def refuse(function, arguments):
        raise PostgrestError(403, "42501", f"permission denied for function {function}")

    monkeypatch.setattr(fake, "_call", refuse)
    with pytest.raises(APIError) as caught:
        suggestions(TestClient(main.app), people["alice"], "guitar")
    assert caught.value.code == "42501"
