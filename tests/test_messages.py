"""Reading and sending chat messages, which needs a mutual match."""
import pytest

import backend.database as database
import main


def match(api, first, second):
    for user, other in ((first, second), (second, first)):
        response = api.post("/api/swipe", headers=user.headers, json={"swiped_id": other.id, "direction": "like"})
        assert response.status_code == 200


def send(api, user, receiver_username, content):
    return api.post("/api/chat", headers=user.headers,
                    json={"receiver_username": receiver_username, "content": content})


def read(api, user, other_username, **params):
    return api.get("/api/chat", headers=user.headers, params={"username": other_username, **params})


def contents(response):
    assert response.status_code == 200
    return [(message["content"], message["you"]) for message in response.json()]


def test_matched_users_read_their_conversation_in_order(api, alice, bob):
    match(api, alice, bob)
    assert send(api, alice, "bob", "Hi Bob").json()["success"] is True
    assert send(api, bob, "alice", "Hello Alice").status_code == 200
    assert send(api, alice, "bob", "Guitar on Friday?").status_code == 200

    conversation = read(api, alice, "bob").json()
    assert [(message["content"], message["you"]) for message in conversation] == [
        ("Hi Bob", 1), ("Hello Alice", 0), ("Guitar on Friday?", 1)]
    assert [message["sent_at"] for message in conversation] == sorted(m["sent_at"] for m in conversation)
    assert [message["you"] for message in read(api, bob, "alice").json()] == [0, 1, 0]


def test_conversations_only_hold_messages_between_the_two_users(api, alice, bob, carol):
    match(api, alice, bob)
    match(api, alice, carol)
    send(api, alice, "bob", "for Bob")
    send(api, alice, "carol", "for Carol")
    send(api, carol, "alice", "from Carol")
    assert [message["content"] for message in read(api, bob, "alice").json()] == ["for Bob"]
    assert [message["content"] for message in read(api, alice, "carol").json()] == ["for Carol", "from Carol"]


def test_users_who_have_not_matched_cannot_read_or_send(api, fake, alice, bob):
    # A like that was not returned is not a match.
    response = api.post("/api/swipe", headers=alice.headers, json={"swiped_id": bob.id, "direction": "like"})
    assert response.status_code == 200

    response = send(api, alice, "bob", "hello?")
    assert response.status_code == 403
    assert response.json() == {"detail": "You can only message users you have matched with"}
    response = read(api, alice, "bob")
    assert response.status_code == 403
    assert response.json() == {"detail": "You can only read conversations with users you have matched with"}
    assert fake.rows("messages") == []


def test_unmatched_users_can_no_longer_read_or_send(api, fake, alice, bob):
    match(api, alice, bob)
    assert send(api, bob, "alice", "Hi Alice").status_code == 200
    response = api.delete("/api/matches", headers=alice.headers, params={"username": "bob"})
    assert response.status_code == 200

    for user, other_username in ((alice, "bob"), (bob, "alice")):
        response = read(api, user, other_username)
        assert response.status_code == 403
        assert response.json() == {"detail": "You can only read conversations with users you have matched with"}
        response = send(api, user, other_username, "Still there?")
        assert response.status_code == 403
        assert response.json() == {"detail": "You can only message users you have matched with"}
    # The messages are kept, but neither of them can read them now
    assert [row["content"] for row in fake.rows("messages")] == ["Hi Alice"]


def test_unknown_username_is_not_found(api, fake, alice):
    for response in (read(api, alice, "nobody"), send(api, alice, "nobody", "hello")):
        assert response.status_code == 404
        assert response.json() == {"detail": "User not found"}
    assert read(api, alice, "").status_code == 404
    assert fake.rows("messages") == []


@pytest.mark.parametrize("body", [
    {"receiver_username": "bob", "content": ""},
    {"receiver_username": "bob", "content": "   \n"},
    {"receiver_username": "bob"},
    {"content": "hello"},
    {"receiver_username": "bob", "content": 42},
])
def test_message_needs_a_receiver_and_some_text(api, fake, alice, bob, body):
    match(api, alice, bob)
    response = api.post("/api/chat", headers=alice.headers, json=body)
    assert response.status_code == 422
    assert fake.rows("messages") == []


@pytest.mark.parametrize("body, message", [
    ('{"receiver_username": "bob", "content": "  "}', "A message needs some text"),
    ('{"receiver_username": "bob", "content": "hi\\u0000"}', "Text cannot contain NUL characters"),
    ('{"receiver_username": "bob", "content": "\\ud83d"}', "Text must be valid Unicode"),
    ('{"receiver_username": "b\\u0000ob", "content": "hi"}', "Text cannot contain NUL characters"),
])
def test_refused_message_text_gets_a_clear_reason(api, fake, alice, bob, body, message):
    match(api, alice, bob)
    response = api.post("/api/chat", headers={**alice.headers, "Content-Type": "application/json"},
                        content=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == message
    assert fake.rows("messages") == []


def test_a_message_has_a_length_limit(api, fake, alice, bob):
    match(api, alice, bob)
    longest = "x" * main.MAX_MESSAGE_LENGTH
    assert send(api, alice, "bob", longest).status_code == 200
    response = send(api, alice, "bob", longest + "x")
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "A message can have at most 2,000 characters"
    assert [row["content"] for row in fake.rows("messages")] == [longest]

    # Characters count, not bytes
    emoji = "\N{GRINNING FACE}" * main.MAX_MESSAGE_LENGTH
    assert send(api, alice, "bob", emoji).status_code == 200
    assert [row["content"] for row in fake.rows("messages")] == [longest, emoji]


def test_messages_saved_before_the_limit_still_load(api, alice, bob):
    match(api, alice, bob)
    longer = "x" * (main.MAX_MESSAGE_LENGTH * 5)
    database.save_message(bob.id, "alice", longer)
    assert contents(read(api, alice, "bob")) == [(longer, 0)]


def test_reading_a_chat_with_a_nul_character_in_the_username_is_refused(api, alice):
    response = read(api, alice, "b\x00ob")
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "Text cannot contain NUL characters"


def test_message_text_is_stored_as_sent(api, fake, alice, bob):
    match(api, alice, bob)
    text = "<img src=x onerror=alert(1)> & see you"
    send(api, alice, "bob", text)
    assert [message["content"] for message in read(api, bob, "alice").json()] == [text]


def test_sending_returns_the_saved_message(api, fake, alice, bob):
    match(api, alice, bob)
    response = send(api, alice, "bob", "Hi Bob")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    [saved] = fake.rows("messages")
    assert body["message"] == {**saved, "you": 1}
    assert saved["content"] == "Hi Bob"
    # The chat page shows it without reading the conversation again, so it must
    # be the same message that a read returns
    assert read(api, alice, "bob").json() == [body["message"]]


def test_after_returns_only_messages_with_a_greater_id(api, alice, bob):
    match(api, alice, bob)
    first = send(api, alice, "bob", "one").json()["message"]
    send(api, bob, "alice", "two")
    third = send(api, alice, "bob", "three").json()["message"]

    assert contents(read(api, alice, "bob", after=0)) == [("one", 1), ("two", 0), ("three", 1)]
    assert contents(read(api, alice, "bob", after=first["id"])) == [("two", 0), ("three", 1)]
    assert contents(read(api, bob, "alice", after=first["id"])) == [("two", 1), ("three", 0)]
    assert contents(read(api, alice, "bob", after=third["id"])) == []
    assert contents(read(api, alice, "bob", after=2**63 - 1)) == []


def test_reading_new_messages_needs_a_match_too(api, alice, bob):
    for response in (read(api, alice, "bob", after=0), read(api, alice, "bob", after=5)):
        assert response.status_code == 403
        assert response.json() == {"detail": "You can only read conversations with users you have matched with"}
    response = read(api, alice, "nobody", after=5)
    assert response.status_code == 404
    assert response.json() == {"detail": "User not found"}


@pytest.mark.parametrize("after, message", [
    ("-1", "Input should be greater than or equal to 0"),
    ("1.5", "Input should be a valid integer, unable to parse string as an integer"),
    ("abc", "Input should be a valid integer, unable to parse string as an integer"),
    ("", "Input should be a valid integer, unable to parse string as an integer"),
    # Message ids are PostgreSQL bigints, and a larger number would make the query fail
    (str(2**63), "Input should be less than or equal to 9223372036854775807"),
])
def test_after_must_be_a_message_id(api, alice, bob, after, message):
    match(api, alice, bob)
    response = read(api, alice, "bob", after=after)
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == message


@pytest.mark.parametrize("after, first", [(0, 0), (2, 1), (3, 2), (9, 5)])
def test_long_conversations_are_read_in_full(api, fake, monkeypatch, alice, bob, carol, after, first):
    # Supabase returns at most its max rows setting, 1,000 by default, so a
    # conversation is read in pages. Here a page holds three rows.
    monkeypatch.setattr(database, "PAGE_SIZE", 3)
    fake.max_rows = 3
    match(api, alice, bob)
    match(api, alice, carol)
    for number in range(8):
        sender, receiver = (alice, bob) if number % 2 == 0 else (bob, alice)
        fake.insert("messages", {"sender_id": sender.id, "receiver_id": receiver.id, "content": f"to bob {number}"})
        # Messages of another conversation in between, which must not end a page early
        fake.insert("messages", {"sender_id": carol.id, "receiver_id": alice.id, "content": f"from carol {number}"})

    expected = [(f"to bob {number}", 1 if number % 2 == 0 else 0) for number in range(8)]
    # Message number n of the conversation with Bob has id 2n + 1. So after=3
    # leaves six messages, two full pages, and after=9 leaves one full page.
    assert contents(read(api, alice, "bob", after=after)) == expected[first:]
    assert len(contents(read(api, alice, "carol"))) == 8


# Messages saved in another order than they were sent, as an import could save
# them, with times written with different UTC offsets, one of them with seconds
# as PostgreSQL writes local mean time in some time zones, and fractions of a
# second of different lengths. The browser tests use them too.
MESSAGE_TIMES = [
    ("no time", None),
    ("third", "2026-03-01T08:45:00.25+00:00"),
    ("infinity", "infinity"),
    ("first", "2026-03-01T09:00:00+01:00"),
    ("-infinity", "-infinity"),
    ("second", "2026-03-01T08:30:00+00:00"),
    ("second, saved later", "2026-03-01T08:30:00+00:00"),
    ("a microsecond later", "2026-03-01T08:50:00.000002+00:00"),
    ("a microsecond earlier", "2026-03-01T08:50:00.000001+00:00"),
    ("just after third", "2026-03-01T08:45:00.5+00:00"),
    ("just before third", "2026-03-01T08:45:00.1+00:00"),
    ("ten seconds later in 1930", "1930-01-01T00:00:10+00:00"),
    ("Amsterdam in 1930", "1930-01-01T00:19:32+00:19:32"),
]
SENT_ORDER = ["-infinity", "Amsterdam in 1930", "ten seconds later in 1930", "first", "second", "second, saved later",
              "just before third", "third", "just after third", "a microsecond earlier", "a microsecond later",
              "infinity", "no time"]


def test_messages_come_in_the_order_they_were_sent(api, fake, alice, bob):
    match(api, alice, bob)
    for content, sent_at in MESSAGE_TIMES:
        fake.insert("messages", {"sender_id": bob.id, "receiver_id": alice.id, "content": content, "sent_at": sent_at})

    # Moments decide, then the id, and the rest as ORDER BY sent_at, id has it
    # in PostgreSQL: -infinity first, infinity after the other times and nulls last
    assert [content for content, _ in contents(read(api, alice, "bob"))] == SENT_ORDER
    assert [content for content, _ in contents(read(api, alice, "bob", after=1))] == [
        content for content in SENT_ORDER if content != "no time"]
