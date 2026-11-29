"""Reading and sending chat messages, which needs a mutual match."""
import pytest


def match(api, first, second):
    for user, other in ((first, second), (second, first)):
        response = api.post("/api/swipe", headers=user.headers, json={"swiped_id": other.id, "direction": "like"})
        assert response.status_code == 200


def send(api, user, receiver_username, content):
    return api.post("/api/chat", headers=user.headers,
                    json={"receiver_username": receiver_username, "content": content})


def read(api, user, other_username):
    return api.get("/api/chat", headers=user.headers, params={"username": other_username})


def test_matched_users_read_their_conversation_in_order(api, alice, bob):
    match(api, alice, bob)
    assert send(api, alice, "bob", "Hi Bob").json() == {"success": True}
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


def test_reading_a_chat_with_a_nul_character_in_the_username_is_refused(api, alice):
    response = read(api, alice, "b\x00ob")
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "Text cannot contain NUL characters"


def test_message_text_is_stored_as_sent(api, fake, alice, bob):
    match(api, alice, bob)
    text = "<img src=x onerror=alert(1)> & see you"
    send(api, alice, "bob", text)
    assert [message["content"] for message in read(api, bob, "alice").json()] == [text]
