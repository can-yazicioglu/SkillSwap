"""End-to-end tests of the pages in Chromium, against the real app and the in-memory Supabase.

The app runs in a background thread. The browser loads supabase_stub.js in
place of supabase-js from the CDN and may not reach any other outside address.
Install the browser once with: python -m playwright install chromium
"""
import dataclasses
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright

import fake_supabase
import main
from backend.database import get_profile, save_profile
from test_messages import MESSAGE_TIMES, SENT_ORDER

STUB = (Path(__file__).resolve().parent / "supabase_stub.js").read_text()
SUPABASE_JS = "https://esm.sh/@supabase/supabase-js@2"
# Toasts disappear after three seconds, so the tests record every one shown
RECORD_ALERTS = """
window.shownAlerts = [];
new MutationObserver((changes) => {
  for (const change of changes) {
    for (const node of change.addedNodes) {
      if (node.classList && node.classList.contains("alert-toast")) {
        window.shownAlerts.push({ className: node.className, text: node.textContent });
      }
    }
  }
}).observe(document, { childList: true, subtree: true });
"""


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch()
        except PlaywrightError as error:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"Chromium is not installed, run: python -m playwright install chromium ({error})")
        yield chromium
        chromium.close()


@pytest.fixture
def open_page(browser, server):
    """Returns a function that opens a page, signed in as the given user or signed out.

    before_load, if given, gets the page before it loads, to add routes. Other
    keyword arguments go to the browser context, such as its locale and time
    zone. Any uncaught error in a page fails the test.
    """
    contexts = []
    page_errors = []

    def open_as(user, path, before_load=None, **context_options):
        context = browser.new_context(base_url=server, **context_options)
        contexts.append(context)
        context.route(re.compile(r"^https?://(?!127\.0\.0\.1[:/])"), lambda route: route.abort())
        context.route(SUPABASE_JS, lambda route: route.fulfill(content_type="text/javascript", body=STUB))
        context.add_init_script(RECORD_ALERTS)
        if user is not None:
            context.add_init_script(f"localStorage.setItem('skillswap-test-token', {user.token!r})")
        page = context.new_page()
        page.on("dialog", lambda dialog: pytest.fail(f"the page opened a dialog: {dialog.message}"))
        page.on("pageerror", lambda error: page_errors.append(f"{path}: {error}"))
        if before_load is not None:
            before_load(page)
        page.goto(path)
        return page

    yield open_as
    for context in contexts:
        context.close()
    assert page_errors == []


def like(fake, user, other):
    fake.insert("swipes", {"swiper_id": user.id, "swiped_id": other.id, "direction": "like"})


def error_alerts(page):
    return [alert["text"] for alert in page.evaluate("window.shownAlerts") if "alert-error" in alert["className"]]


def success_alerts(page):
    return [alert["text"] for alert in page.evaluate("window.shownAlerts") if "alert-success" in alert["className"]]


def fail_swipe_requests(page, method):
    """Answers every request of this method to /api/swipe with a server error."""
    page.route("**/api/swipe", lambda route: route.fulfill(status=500, content_type="text/plain",
                                                           body="Internal Server Error")
               if route.request.method == method else route.fallback())


def test_the_card_says_how_their_skills_fit_yours(fake, open_page, alice, bob, carol):
    save_profile(alice.id, "", teach_skills=["Guitar"], learn_skills=["Python", "Go"])
    save_profile(bob.id, "", teach_skills=["Piano"], learn_skills=["Guitar"])
    save_profile(carol.id, "", teach_skills=["Go", "Rust", "Python"], learn_skills=["Guitar"])
    dave = fake.add_user("dave@example.com", "dave")
    save_profile(dave.id, "", teach_skills=["Guitar"], learn_skills=["Go"])
    fit = "#profile-fit"
    shared = ".skill-tag-shared"

    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("carol")
    expect(page.locator(fit)).to_have_text("Can teach you Go and Python, and wants to learn Guitar from you")
    expect(page.locator(f"#teach-skills {shared}")).to_have_text(["Go", "Python"])
    expect(page.locator(f"#learn-skills {shared}")).to_have_text(["Guitar"])
    expect(page.locator("#teach-skills .skill-tag")).to_have_text(["Go", "Rust", "Python"])

    page.click("#btn-pass")
    expect(page.locator("#profile-name")).to_have_text("bob")
    expect(page.locator(fit)).to_have_text("Wants to learn Guitar from you")
    expect(page.locator(shared)).to_have_text(["Guitar"])

    # Teaching what you teach and learning what you learn is no fit
    page.click("#btn-pass")
    expect(page.locator("#profile-name")).to_have_text("dave")
    expect(page.locator(fit)).to_be_hidden()
    expect(page.locator(fit)).to_have_text("")
    expect(page.locator(shared)).to_have_count(0)
    expect(page.locator("#teach-skills .skill-tag")).to_have_text(["Guitar"])
    assert error_alerts(page) == []


def test_the_card_works_with_an_older_copy_of_the_page(fake, open_page, alice, bob):
    # A browser can keep swipe.html from before the skill fit line and still load the new script
    old_page = (main.TEMPLATES_DIR / "swipe.html").read_text().replace(
        '<p class="swipe-fit" id="profile-fit" hidden></p>', "")
    assert "profile-fit" not in old_page
    save_profile(alice.id, "", teach_skills=[], learn_skills=["Python"])
    save_profile(bob.id, "", teach_skills=["Python"], learn_skills=[])

    def serve_old_page(page):
        page.route(lambda url: urlparse(url).path == "/swipe",
                   lambda route: route.fulfill(content_type="text/html", body=old_page))

    page = open_page(alice, "/swipe", before_load=serve_old_page)
    expect(page.locator("#profile-name")).to_have_text("bob")
    expect(page.locator("#teach-skills .skill-tag-shared")).to_have_text(["Python"])
    expect(page.locator("#btn-like")).to_be_enabled()
    expect(report_button(page, "bob")).to_be_enabled()
    assert error_alerts(page) == []


def test_keep_swiping_closes_the_match_popup_without_another_swipe(fake, open_page, alice, bob):
    like(fake, bob, alice)
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")

    page.click("#btn-like")
    expect(page.locator("#match-overlay")).to_be_visible()
    expect(page.locator("#match-desc")).to_have_text("You and bob can now message each other")
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")

    requests = []
    page.on("request", lambda request: requests.append(f"{request.method} {request.url}"))
    page.click("#btn-keep-swiping")
    expect(page.locator("#match-overlay")).to_be_hidden()
    page.wait_for_timeout(1000)
    assert [request for request in requests if request.startswith("POST")] == []
    assert error_alerts(page) == []
    assert [(row["swiper_id"], row["direction"]) for row in fake.rows("swipes")] == [
        (bob.id, "like"), (alice.id, "like")]
    assert len(fake.rows("matches")) == 1


def test_the_second_click_of_a_double_click_on_keep_swiping_does_nothing(fake, open_page, alice, bob, carol):
    like(fake, bob, alice)
    page = open_swipe_on(open_page, alice, bob)
    page.click("#btn-like")
    expect(page.locator("#match-overlay")).to_be_visible()
    expect(page.locator("#profile-name")).to_have_text("carol")
    # The first click of a double click on Keep swiping closes the popup, and
    # the second one lands on Pass behind it, as it can on a phone
    page.click("#btn-keep-swiping")
    expect(page.locator("#match-overlay")).to_be_hidden()
    second_click(page, page.locator("#btn-pass"))
    page.wait_for_timeout(600)
    expect(page.locator("#profile-name")).to_have_text("carol")
    assert fake.rows("swipes", swiper_id=alice.id, swiped_id=carol.id) == []
    # Only that click does nothing
    page.click("#btn-pass")
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")
    assert [row["direction"] for row in fake.rows("swipes", swiper_id=alice.id, swiped_id=carol.id)] == ["pass"]


def test_a_double_click_saves_one_swipe(fake, open_page, alice, bob, carol):
    # Without skills that fit, the queue goes in id order
    first, second = sorted([bob, carol], key=lambda user: user.id)
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text(first.username)
    page.dblclick("#btn-like")
    expect(page.locator("#profile-name")).to_have_text(second.username)
    page.wait_for_timeout(1000)
    assert [row["swiped_id"] for row in fake.rows("swipes", swiper_id=alice.id)] == [first.id]
    assert error_alerts(page) == []
    expect(page.locator("#profile-name")).to_have_text(second.username)


def test_the_match_popup_waits_until_the_like_is_saved(fake, open_page, alice, bob):
    like(fake, bob, alice)
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")
    fail_swipe_requests(page, "POST")
    page.click("#btn-like")
    expect(page.locator(".alert-error")).to_have_text("Something went wrong (error 500)")
    expect(page.locator("#profile-name")).to_have_text("bob")
    expect(page.locator("#match-overlay")).to_be_hidden()
    assert fake.rows("matches") == []


def test_clicks_before_the_first_profile_appears_do_nothing(fake, open_page, alice, bob):
    held = []

    def hold_first_load(route):
        if route.request.method == "GET" and not held:
            held.append(route)
        else:
            route.fallback()

    page = open_page(alice, "/swipe", before_load=lambda page: page.route("**/api/swipe", hold_first_load))
    # The buttons are wired up before the first profile is requested
    deadline = time.monotonic() + 10
    while not held:
        assert time.monotonic() < deadline, "the page never asked for a profile"
        page.wait_for_timeout(50)
    expect(page.locator("#profile-name")).to_have_text("Loading...")
    page.click("#btn-like")
    page.click("#btn-pass")
    page.wait_for_timeout(600)
    held[0].fallback()
    expect(page.locator("#profile-name")).to_have_text("bob")
    page.wait_for_timeout(600)
    assert fake.rows("swipes") == []
    assert error_alerts(page) == []


def test_a_profile_that_cannot_be_loaded_shows_the_error(fake, open_page, alice, bob):
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")
    fail_swipe_requests(page, "GET")
    page.click("#btn-pass")
    expect(page.locator(".alert-error")).to_have_text("Something went wrong (error 500)")
    expect(page.locator("#profile-name")).to_have_text("Could not load a profile")
    expect(page.locator("#btn-like")).to_be_disabled()
    expect(page.locator("#btn-pass")).to_be_disabled()
    expect(page.locator("#swipe-card .report-btn")).to_be_disabled()
    assert [row["swiped_id"] for row in fake.rows("swipes", swiper_id=alice.id)] == [bob.id]


def test_a_like_after_the_session_ended_announces_no_match(fake, open_page, alice, bob):
    like(fake, bob, alice)
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")
    # A 204 answer keeps the page in place when it sends the browser to the login page
    page.route("**/login", lambda route: route.fulfill(status=204))
    page.evaluate("localStorage.removeItem('skillswap-test-token')")
    page.click("#btn-like")
    expect(page.locator(".alert-error")).to_have_text("Please log in again")
    expect(page.locator("#match-overlay")).to_be_hidden()
    assert fake.rows("swipes", swiper_id=alice.id) == []


def test_send_a_message_opens_the_chat_with_the_new_match(fake, open_page, alice, bob, carol):
    like(fake, bob, alice)
    fake.insert("swipes", {"swiper_id": alice.id, "swiped_id": carol.id, "direction": "pass"})
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")

    page.click("#btn-like")
    link = page.locator("#match-overlay a", has_text="Send a Message")
    expect(link).to_have_attribute("href", "/chat?username=bob")
    link.click()
    expect(page).to_have_url(re.compile(r"/chat\?username=bob$"))
    expect(page.locator("#chat-username")).to_have_text("bob")
    assert error_alerts(page) == []


def test_chat_sends_and_shows_messages(fake, open_page, alice, bob):
    like(fake, alice, bob)
    like(fake, bob, alice)
    fake.insert("messages", {"sender_id": bob.id, "receiver_id": alice.id, "content": "Hi Alice"})
    page = open_page(alice, "/chat?username=bob")
    expect(page.locator("#message-list .message-received")).to_have_text(re.compile(r"^Hi Alice"))

    page.fill("#message-input", "  Guitar on Friday?  ")
    page.press("#message-input", "Enter")
    expect(page.locator("#message-list .message-sent")).to_have_text(re.compile(r"^Guitar on Friday\?"))
    expect(page.locator("#message-input")).to_have_value("")
    assert [row["content"] for row in fake.rows("messages", sender_id=alice.id)] == ["Guitar on Friday?"]


def test_user_content_is_shown_as_text_and_never_run(fake, open_page, alice, carol):
    payload = '<img src=x onerror="window.injected=1">'
    name = f"m{payload}"
    mallory = fake.add_user("mallory@example.com", name)
    fake.update("profiles", {"bio": f"bio {payload}"}, id=mallory.id)
    skill = fake.insert("skills", {"name": f"skill {payload}"})
    fake.insert("user_skills", {"user_id": mallory.id, "skill_id": skill["id"], "type": "teach"})
    # Carol wants to learn it, so her card for Mallory names it in the skill fit too
    fake.insert("user_skills", {"user_id": carol.id, "skill_id": skill["id"], "type": "learn"})
    like(fake, alice, mallory)
    like(fake, mallory, alice)
    fake.insert("messages", {"sender_id": mallory.id, "receiver_id": alice.id, "content": f"hello {payload}"})
    fake.insert("swipes", {"swiper_id": carol.id, "swiped_id": alice.id, "direction": "pass"})

    swipe_page = open_page(carol, "/swipe")
    pages = [
        (swipe_page, "#profile-name", name),
        (swipe_page, "#teach-skills .skill-tag", f"skill {payload}"),
        (swipe_page, "#profile-fit", f"Can teach you skill {payload}"),
        (swipe_page, "#profile-bio", f"bio {payload}"),
        (open_page(alice, "/matches"), ".match-username", name),
        (open_page(alice, "/matches"), ".match-last-message", f"hello {payload}"),
        (open_page(alice, f"/chat?username={quote(name)}"), "#message-list .message-received div", f"hello {payload}"),
        (open_page(alice, f"/chat?username={quote(name)}"), "#chat-username", name),
        (open_page(mallory, "/profile"), "#bio", f"bio {payload}"),
    ]
    for page, selector, text in pages:
        expect(page.locator(selector).first).to_have_text(text)
        assert page.locator("img[src=x]").count() == 0
        assert page.evaluate("window.injected") is None

    # So does the dialog that asks before an unmatch
    page = open_page(alice, "/matches")
    unmatch_button(page, name).click()
    expect(page.get_by_role("alertdialog").get_by_role("heading")).to_have_text(f"Unmatch {name}?")
    assert page.locator("img[src=x]").count() == 0
    assert page.evaluate("window.injected") is None


def test_another_site_cannot_show_a_page_in_a_frame(open_page, server):
    # Another site could otherwise lay a page of the app under its own content
    # and trick someone into clicking Like, Unmatch or Report there. For the
    # browser, localhost is another site than 127.0.0.1, so a page served from
    # there frames the app.
    other_site = server.replace("127.0.0.1", "localhost")
    page = open_page(None, f"{other_site}/no-such-page", before_load=lambda page: page.route(
        f"{other_site}/**", lambda route: route.continue_()))
    page.evaluate("""(address) => new Promise((resolve) => {
        const frame = document.createElement("iframe");
        frame.addEventListener("load", resolve, { once: true });
        frame.src = address;
        document.body.append(frame);
    })""", f"{server}/swipe")
    assert [frame.url for frame in page.frames[1:]] == ["chrome-error://chromewebdata/"]


# The chat checks for new messages every three seconds. The tests stop the
# page's clock and move it on to make the page check, and the page records the
# after value of each conversation read as it sends it.
POLL = 3000
CLOCK_START = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
RECORD_CHAT_READS = """
window.chatReads = [];
const pageFetch = window.fetch;
window.fetch = function (resource, options) {
  const url = new URL(String(resource), location.href);
  if (url.pathname === "/api/chat" && (options?.method ?? "GET") === "GET") {
    window.chatReads.push(url.searchParams.get("after"));
  }
  return pageFetch.apply(this, arguments);
};
"""
BUBBLES = "#message-list :is(.message-sent, .message-received)"
MESSAGE_TEXTS = f"{BUBBLES} > div:first-child"
NOTICE = "#message-list .chat-notice"
STATUS = "#chat-status"


def stop_clock(page):
    """Stops the clock of a page that has not loaded yet, so that its timers run only when the test moves it"""
    page.clock.install(time=CLOCK_START)
    page.clock.pause_at(CLOCK_START + timedelta(seconds=1))


def open_chat(open_page, user, username, before_load=None):
    """Opens the chat with the page's clock stopped, so that it checks only when the test moves the clock."""
    def prepare(page):
        stop_clock(page)
        page.add_init_script(RECORD_CHAT_READS)
        if before_load is not None:
            before_load(page)

    path = "/chat" if username is None else f"/chat?username={quote(username)}"
    return open_page(user, path, before_load=prepare)


def chat_reads(page):
    """The after value of each conversation read the page has sent"""
    return page.evaluate("window.chatReads")


def message(fake, sender, receiver, content, sent_at=None):
    row = {"sender_id": sender.id, "receiver_id": receiver.id, "content": content}
    if sent_at is not None:
        row["sent_at"] = sent_at
    return fake.insert("messages", row)


def matched(fake, user, other):
    like(fake, user, other)
    like(fake, other, user)


def set_hidden(page, hidden):
    """Hides or shows the page as switching tabs would"""
    page.evaluate("""hidden => {
        Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
        Object.defineProperty(document, "visibilityState", { configurable: true,
            get: () => hidden ? "hidden" : "visible" });
        document.dispatchEvent(new Event("visibilitychange"));
    }""", hidden)


def fail_chat_reads(page, **response):
    """Answers every conversation read with this response"""
    page.route(lambda url: urlparse(url).path == "/api/chat",
               lambda route: route.fulfill(**response) if route.request.method == "GET" else route.fallback())


def test_new_messages_appear_without_a_reload(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")
    page = open_chat(open_page, alice, "bob")
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["Hi Alice"])

    message(fake, bob, alice, "Guitar on Friday?")
    page.clock.run_for(POLL)
    expect(texts).to_have_text(["Hi Alice", "Guitar on Friday?"])
    expect(page.locator(f"{BUBBLES}.message-received")).to_have_count(2)

    # Recent messages are asked for again, and each is still shown once. A
    # message sent from another device shows as sent.
    message(fake, alice, bob, "Yes, at six")
    page.clock.run_for(POLL)
    expect(texts).to_have_text(["Hi Alice", "Guitar on Friday?", "Yes, at six"])
    expect(page.locator(f"{BUBBLES}.message-sent")).to_have_text([re.compile(r"^Yes, at six")])
    assert chat_reads(page) == ["0", "0", "0"]
    assert error_alerts(page) == []


def test_a_message_saved_after_a_newer_one_still_appears_in_its_place(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")

    # Bob sends two messages at once. The database numbers "first" before
    # "second", but "second" is saved first, so a check sees it alone.
    first = message(fake, bob, alice, "first")
    second = message(fake, bob, alice, "second")
    assert first["id"] < second["id"] and first["sent_at"] < second["sent_at"]
    [saving] = [row for row in fake.tables["messages"] if row["id"] == first["id"]]
    fake.tables["messages"].remove(saving)
    page.clock.run_for(POLL)
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["second"])

    fake.tables["messages"].append(saving)
    page.clock.run_for(POLL)
    expect(texts).to_have_text(["first", "second"])


def test_only_recent_messages_are_asked_for_again(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "one", "2026-01-01T10:00:00+00:00")
    message(fake, alice, bob, "two", "2026-01-01T10:00:30+00:00")
    message(fake, bob, alice, "three", "2026-01-01T11:00:00+00:00")
    message(fake, alice, bob, "four", "2026-01-01T11:00:30+00:00")
    page = open_chat(open_page, alice, "bob")
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_count(4)

    # One and two were sent over a minute before the newest message, so no
    # message with a lower id can still be on its way
    message(fake, bob, alice, "five", "2026-01-01T11:00:40+00:00")
    page.clock.run_for(POLL)
    expect(texts).to_have_count(5)
    assert chat_reads(page) == ["0", "2"]

    # A message is settled too once a check that worked was sent a minute
    # after the page showed it. The first check after a minute on the page
    # settles the messages shown before, five included, for the next check,
    # but not six, which that check brings.
    message(fake, bob, alice, "six", "2026-01-01T11:00:50+00:00")
    page.clock.fast_forward(61000)
    expect(texts).to_have_count(6)
    message(fake, alice, bob, "seven", "2026-01-01T11:00:55+00:00")
    page.clock.run_for(POLL)
    expect(texts).to_have_text(["one", "two", "three", "four", "five", "six", "seven"])
    assert chat_reads(page) == ["0", "2", "2", "5"]


def test_a_message_that_came_while_the_page_was_hidden_appears(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    # Bob's message comes just before Alice sends hers and puts the page away
    message(fake, bob, alice, "Are you free on Friday?")
    page.fill("#message-input", "Talk later")
    page.press("#message-input", "Enter")
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["Talk later"])
    set_hidden(page, True)
    page.clock.run_for(61000)

    # A minute on the page does not settle her message, since no check was
    # sent in that time, so the check when she comes back still asks for Bob's
    set_hidden(page, False)
    expect(texts).to_have_text(["Are you free on Friday?", "Talk later"])
    assert chat_reads(page) == ["0", "0"]


def test_a_message_that_came_while_checks_failed_appears(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")
    page = open_chat(open_page, alice, "bob")
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["Hi Alice"])
    fail_chat_reads(page, status=503, content_type="text/plain", body="Service Unavailable")
    message(fake, bob, alice, "Are you free on Friday?")
    page.fill("#message-input", "Hello?")
    page.press("#message-input", "Enter")
    expect(texts).to_have_text(["Hi Alice", "Hello?"])

    # Checks fail for over two minutes while Alice's messages still go through
    page.clock.run_for(POLL)
    status = page.locator(STATUS)
    for seconds in (6, 12, 24, 48):
        expect(status).to_have_text(f"New messages could not be loaded. Trying again in {seconds} seconds.")
        page.clock.run_for(seconds * 1000)
    expect(status).to_have_text("New messages could not be loaded. Trying again in 60 seconds.")
    page.unroute_all()
    page.clock.run_for(60000)
    expect(texts).to_have_text(["Hi Alice", "Are you free on Friday?", "Hello?"])
    expect(status).to_have_text("")
    assert chat_reads(page)[-1] == "0"


def test_a_sent_message_does_not_settle_the_messages_before_it(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")
    page = open_chat(open_page, alice, "bob")
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["Hi Alice"])
    fail_chat_reads(page, status=503, content_type="text/plain", body="Service Unavailable")
    message(fake, bob, alice, "Are you free on Friday?")
    page.fill("#message-input", "Hello?")
    page.press("#message-input", "Enter")
    expect(texts).to_have_text(["Hi Alice", "Hello?"])

    # Alice's next message is sent over a minute after her first, but only a
    # check shows which messages the database has saved, so it settles nothing
    fake.pass_time(61)
    page.fill("#message-input", "Anyone there?")
    page.press("#message-input", "Enter")
    expect(texts).to_have_text(["Hi Alice", "Hello?", "Anyone there?"])
    page.unroute_all()
    page.clock.run_for(POLL)
    expect(texts).to_have_text(["Hi Alice", "Are you free on Friday?", "Hello?", "Anyone there?"])
    assert chat_reads(page) == ["0", "0"]


def test_a_message_sent_before_the_conversation_loads_does_not_hide_it(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")
    message(fake, bob, alice, "Guitar on Friday?")
    page = open_chat(open_page, alice, "bob", before_load=lambda page: fail_chat_reads(
        page, status=503, content_type="text/plain", body="Service Unavailable"))
    status = page.locator(STATUS)
    expect(status).to_have_text("Messages could not be loaded. Trying again in 6 seconds.")
    page.fill("#message-input", "Yes, at six")
    page.press("#message-input", "Enter")
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["Yes, at six"])

    # The conversation loads in full when the checks work again, over two minutes later
    for seconds in (6, 12, 24, 48):
        expect(status).to_have_text(f"Messages could not be loaded. Trying again in {seconds} seconds.")
        page.clock.run_for(seconds * 1000)
    expect(status).to_have_text("Messages could not be loaded. Trying again in 60 seconds.")
    page.unroute_all()
    page.clock.run_for(60000)
    expect(texts).to_have_text(["Hi Alice", "Guitar on Friday?", "Yes, at six"])
    expect(status).to_have_text("")
    assert set(chat_reads(page)) == {"0"}


def test_a_check_that_gets_no_answer_is_given_up_and_tried_again(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    held = []
    page.route(lambda url: urlparse(url).path == "/api/chat",
               lambda route: route.fallback() if held else held.append(route))
    page.clock.run_for(POLL)
    deadline = time.monotonic() + 10
    while not held:
        assert time.monotonic() < deadline, "the page did not check for new messages"
        page.wait_for_timeout(20)

    status = page.locator(STATUS)
    page.clock.run_for(14999)
    page.wait_for_timeout(200)
    expect(status).to_have_text("")
    page.clock.run_for(1)
    expect(status).to_have_text("New messages could not be loaded. Trying again in 6 seconds.")
    message(fake, bob, alice, "Hello?")
    page.clock.run_for(6000)
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["Hello?"])
    expect(status).to_have_text("")
    assert len(chat_reads(page)) == 3

    # The same goes for a check that waits for supabase-js to renew the session
    page.evaluate("""() => { window.supabaseStubSessionWait = new Promise((resolve) => {
        window.renewSession = resolve; }); }""")
    page.clock.run_for(POLL)
    page.clock.run_for(14999)
    page.wait_for_timeout(200)
    expect(status).to_have_text("")
    page.clock.run_for(1)
    expect(status).to_have_text("New messages could not be loaded. Trying again in 6 seconds.")
    page.evaluate("() => { window.supabaseStubSessionWait = null; window.renewSession(); }")
    message(fake, bob, alice, "Still there?")
    page.clock.run_for(6000)
    expect(texts).to_have_text(["Hello?", "Still there?"])
    expect(status).to_have_text("")


def test_a_session_that_cannot_be_renewed_for_now_is_tried_again(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    # What supabase-js answers when the access token has expired and Supabase
    # Auth cannot be reached to renew it. It keeps the session for a later try.
    page.evaluate("""() => { window.supabaseStubSessionError = {
        name: "AuthRetryableFetchError", message: "Failed to fetch", status: 0 }; }""")
    page.clock.run_for(POLL)
    status = page.locator(STATUS)
    expect(status).to_have_text("New messages could not be loaded. Trying again in 6 seconds.")
    page.fill("#message-input", "Hello?")
    page.press("#message-input", "Enter")
    expect(page.locator(".alert-error")).to_have_text(
        "The message could not be sent. Check your connection and try again.")
    expect(page.locator("#message-input")).to_have_value("Hello?")

    page.evaluate("() => { window.supabaseStubSessionError = null; }")
    message(fake, bob, alice, "Back online")
    page.clock.run_for(6000)
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Back online"])
    expect(status).to_have_text("")
    assert urlparse(page.url).path == "/chat"

    # A session that Supabase Auth refused to renew is gone, so the page goes to the login
    page.route(lambda url: urlparse(url).path == "/login",
               lambda route: route.fulfill(content_type="text/html", body="<title>Login</title>"))
    page.evaluate("""() => {
        localStorage.removeItem("skillswap-test-token");
        window.supabaseStubSessionError = { name: "AuthApiError", message: "Invalid Refresh Token", status: 400 };
    }""")
    page.clock.run_for(POLL)
    expect(page).to_have_url(re.compile(r"/login$"))


def test_messages_are_shown_in_the_order_the_api_gives_them(fake, api, open_page, alice, bob):
    matched(fake, alice, bob)
    for content, sent_at in MESSAGE_TIMES:
        fake.insert("messages", {"sender_id": bob.id, "receiver_id": alice.id, "content": content, "sent_at": sent_at})
    page = open_chat(open_page, alice, "bob")
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(SENT_ORDER)

    # Messages that arrive later go to their places as well
    message(fake, bob, alice, "newest", "2026-03-01T09:30:00+00:00")
    message(fake, alice, bob, "late arrival", "2026-03-01T08:40:00+00:00")
    page.clock.run_for(POLL)
    order = ["-infinity", "Amsterdam in 1930", "ten seconds later in 1930", "first", "second", "second, saved later",
             "late arrival", "just before third", "third", "just after third", "a microsecond earlier",
             "a microsecond later", "newest", "infinity", "no time"]
    expect(texts).to_have_text(order)
    response = api.get("/api/chat", headers=alice.headers, params={"username": "bob"})
    assert [row["content"] for row in response.json()] == order


def test_a_hidden_page_does_not_check_and_checks_when_shown(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    set_hidden(page, True)
    message(fake, bob, alice, "Are you there?")
    page.clock.run_for(10 * POLL)
    assert chat_reads(page) == ["0"]

    # Coming back checks at once, without waiting for the clock
    set_hidden(page, False)
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["Are you there?"])
    expect(page.locator(NOTICE)).to_have_count(0)
    assert chat_reads(page) == ["0", "0"]

    # A check that is on its way when the page is hidden still shows what it
    # brings, and no other check follows it
    held = []
    page.route(lambda url: urlparse(url).path == "/api/chat",
               lambda route: route.fallback() if held else held.append(route))
    page.clock.run_for(POLL)
    deadline = time.monotonic() + 10
    while not held:
        assert time.monotonic() < deadline, "the page did not check for new messages"
        page.wait_for_timeout(20)
    set_hidden(page, True)
    message(fake, bob, alice, "Still there?")
    held[0].fallback()
    expect(texts).to_have_text(["Are you there?", "Still there?"])
    page.clock.run_for(10 * POLL)
    assert len(chat_reads(page)) == 3


def test_failed_checks_are_tried_again_less_and_less_often(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    fail_chat_reads(page, status=500, content_type="text/plain", body="Internal Server Error")
    status = page.locator(STATUS)
    expect(status).to_have_text("")

    page.clock.run_for(POLL)
    for checks, seconds in enumerate((6, 12, 24, 48, 60), start=2):
        expect(status).to_have_text(f"New messages could not be loaded. Trying again in {seconds} seconds.")
        assert contrast(status) >= 4.5
        assert len(chat_reads(page)) == checks
        page.clock.run_for(seconds * 1000 - 1)
        assert len(chat_reads(page)) == checks
        if seconds == 60:
            page.unroute_all()
            message(fake, bob, alice, "Back again")
        page.clock.run_for(1)
        assert len(chat_reads(page)) == checks + 1
        expect(page.locator("#message-input")).to_be_enabled()

    # A check that works clears the line, and the next one comes at the usual time
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Back again"])
    expect(status).to_have_text("")
    page.clock.run_for(POLL - 1)
    assert len(chat_reads(page)) == 7
    # When that one fails, the waits start again from the shortest
    fail_chat_reads(page, status=500, content_type="text/plain", body="Internal Server Error")
    page.clock.run_for(1)
    assert len(chat_reads(page)) == 8
    expect(status).to_have_text("New messages could not be loaded. Trying again in 6 seconds.")
    assert error_alerts(page) == []


def test_a_check_after_the_connection_returns_comes_at_once(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    page.context.set_offline(True)
    page.clock.run_for(POLL)
    status = page.locator(STATUS)
    expect(status).to_have_text("New messages could not be loaded. Trying again in 6 seconds.")

    message(fake, bob, alice, "Hello?")
    page.context.set_offline(False)
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hello?"])
    expect(status).to_have_text("")
    assert len(chat_reads(page)) == 3


def test_a_conversation_that_cannot_load_says_so_and_tries_again(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")
    page = open_chat(open_page, alice, "bob", before_load=lambda page: fail_chat_reads(
        page, status=503, content_type="text/plain", body="Service Unavailable"))
    status = page.locator(STATUS)
    expect(status).to_have_text("Messages could not be loaded. Trying again in 6 seconds.")
    expect(page.locator(NOTICE)).to_have_text("Loading messages...")
    expect(page.locator("#chat-username")).to_have_text("bob")

    page.unroute_all()
    page.clock.run_for(6000)
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hi Alice"])
    expect(status).to_have_text("")
    expect(page.locator(NOTICE)).to_have_count(0)


@pytest.mark.parametrize("status_code, detail", [
    (403, "You can only read conversations with users you have matched with"),
    (404, "User not found"),
    (401, "Not authenticated"),
])
def test_the_chat_stops_when_the_conversation_is_closed(fake, open_page, alice, bob, status_code, detail):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hi Alice"])
    fail_chat_reads(page, status=status_code, json={"detail": detail})
    page.clock.run_for(POLL)

    status = page.locator(STATUS)
    expect(status).to_have_text(detail)
    expect(status).to_have_class(re.compile(r"\bchat-status-error\b"))
    assert contrast(status) >= 4.5
    expect(page.locator("#message-input")).to_be_disabled()
    expect(page.locator("#send-btn")).to_be_disabled()
    # There is no match left to end. The other user can still be reported
    # when the match ended, but not when they are gone or the session ended.
    expect(page.locator(".unmatch-btn")).to_have_count(0)
    expect(report_button(page, "bob")).to_have_count(1 if status_code == 403 else 0)
    # Messages already shown stay, and the page stops asking
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hi Alice"])
    page.clock.run_for(20 * POLL)
    assert len(chat_reads(page)) == 2


def test_a_chat_with_an_unknown_or_missing_user_says_why(fake, open_page, alice):
    page = open_chat(open_page, alice, "nobody")
    expect(page.locator(STATUS)).to_have_text("User not found")
    expect(page.locator("#chat-username")).to_have_text("nobody")
    expect(page.locator(NOTICE)).to_have_count(0)
    expect(page.locator("#message-input")).to_be_disabled()
    expect(page.locator(".unmatch-btn")).to_have_count(0)
    expect(page.locator(".report-btn")).to_have_count(0)

    page = open_chat(open_page, alice, None)
    expect(page.locator(STATUS)).to_have_text("Choose someone to chat with from your matches.")
    expect(page.locator("#chat-username")).to_have_text("Chat")
    expect(page.locator("#send-btn")).to_be_disabled()
    expect(page.locator(".unmatch-btn")).to_have_count(0)
    expect(page.locator(".report-btn")).to_have_count(0)
    page.clock.run_for(5 * POLL)
    assert chat_reads(page) == []
    assert error_alerts(page) == []


def test_an_empty_conversation_invites_the_first_message(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    notice = page.locator(NOTICE)
    expect(notice).to_have_text("No messages yet. Say hello!")
    assert contrast(notice) >= 4.5
    page.fill("#message-input", "Hello Bob")
    page.press("#message-input", "Enter")
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hello Bob"])
    expect(notice).to_have_count(0)
    # The message comes from the server's answer, before the next check
    assert chat_reads(page) == ["0"]
    assert [row["content"] for row in fake.rows("messages")] == ["Hello Bob"]
    # No toast for a message that is plainly in the conversation
    assert page.evaluate("window.shownAlerts") == []


def test_the_chat_is_labelled_for_screen_readers(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")
    held = []

    def hold_first_read(route):
        if route.request.method == "GET" and not held:
            held.append(route)
        else:
            route.fallback()

    page = open_chat(open_page, alice, "bob", before_load=lambda page: page.route(
        lambda url: urlparse(url).path == "/api/chat", hold_first_read))
    deadline = time.monotonic() + 10
    while not held:
        assert time.monotonic() < deadline, "the page did not load the conversation"
        page.wait_for_timeout(20)
    # The list becomes a log, which screen readers read new messages from, once
    # the conversation has loaded, so they do not read all of it
    messages = page.locator("#message-list")
    expect(page.locator(NOTICE)).to_have_text("Loading messages...")
    expect(messages).not_to_have_attribute("role", "log")
    held[0].fallback()
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hi Alice"])
    expect(messages).to_have_role("log")
    expect(messages).to_have_accessible_name("Messages with bob")
    expect(page.get_by_role("heading", name="bob")).to_be_visible()
    expect(page.get_by_role("link", name="Back to matches")).to_have_attribute("href", "/matches")
    expect(page.get_by_role("textbox", name="Message")).to_be_editable()
    expect(page.locator(STATUS)).to_have_role("status")


def test_a_double_enter_sends_a_message_once(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    held = []

    def hold_first_send(route):
        if route.request.method == "POST" and not held:
            held.append(route)
        else:
            route.fallback()

    page = open_chat(open_page, alice, "bob",
                     before_load=lambda page: page.route(lambda url: urlparse(url).path == "/api/chat", hold_first_send))
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    page.fill("#message-input", "Guitar on Friday?")
    page.press("#message-input", "Enter")
    deadline = time.monotonic() + 10
    while not held:
        assert time.monotonic() < deadline, "the page did not send the message"
        page.wait_for_timeout(20)
    page.press("#message-input", "Enter")
    expect(page.locator("#send-btn")).to_be_disabled()
    # What is typed while the message is on its way stays in the input
    page.fill("#message-input", "Or Saturday")
    held[0].fallback()

    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Guitar on Friday?"])
    expect(page.locator("#send-btn")).to_be_enabled()
    expect(page.locator("#message-input")).to_have_value("Or Saturday")
    page.wait_for_timeout(500)
    assert [row["content"] for row in fake.rows("messages")] == ["Guitar on Friday?"]
    expect(page.locator(MESSAGE_TEXTS)).to_have_count(1)


def test_the_send_button_gives_the_focus_back_to_the_input(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    page.fill("#message-input", "See you there")
    page.dblclick("#send-btn")
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["See you there"])
    expect(page.locator("#message-input")).to_be_focused()
    expect(page.locator("#message-input")).to_have_value("")
    page.wait_for_timeout(500)
    assert [row["content"] for row in fake.rows("messages")] == ["See you there"]


@pytest.mark.parametrize("response, alert", [
    ({"status": 500, "content_type": "text/plain", "body": "Internal Server Error"}, "Something went wrong (error 500)"),
    ({"status": 422, "json": {"detail": [{"msg": "Text cannot contain NUL characters"}]}},
     "Text cannot contain NUL characters"),
    (None, "The message could not be sent. Check your connection and try again."),
])
def test_a_message_that_is_not_sent_stays_in_the_input(fake, open_page, alice, bob, response, alert):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    page.route(lambda url: urlparse(url).path == "/api/chat",
               lambda route: (route.abort() if response is None else route.fulfill(**response))
               if route.request.method == "POST" else route.fallback())
    page.fill("#message-input", "Guitar on Friday?")
    page.press("#message-input", "Enter")
    expect(page.locator(".alert-error")).to_have_text(alert)
    expect(page.locator("#message-input")).to_have_value("Guitar on Friday?")
    expect(page.locator("#send-btn")).to_be_enabled()
    expect(page.locator(MESSAGE_TEXTS)).to_have_count(0)
    expect(page.locator(STATUS)).to_have_text("")


def test_a_message_over_the_length_limit_stays_in_the_input(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    # The second one is longer than a request body may be
    for text, alert in [("x" * (main.MAX_MESSAGE_LENGTH + 1), "A message can have at most 2,000 characters"),
                        ("x" * main.MAX_BODY_SIZE, "This is too long to send. Shorten it and try again.")]:
        page.fill("#message-input", text)
        page.press("#message-input", "Enter")
        expect(page.locator(".alert-error")).to_have_text(alert)
        expect(page.locator("#message-input")).to_have_value(text)
        expect(page.locator("#send-btn")).to_be_enabled()
    expect(page.locator(MESSAGE_TEXTS)).to_have_count(0)
    assert fake.rows("messages") == []


@pytest.mark.parametrize("status_code, detail", [
    (403, "You can only message users you have matched with"),
    (404, "User not found"),
    (401, "Not authenticated"),
])
def test_a_send_to_a_closed_conversation_stops_the_chat(fake, open_page, alice, bob, status_code, detail):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    page.route(lambda url: urlparse(url).path == "/api/chat",
               lambda route: route.fulfill(status=status_code, json={"detail": detail})
               if route.request.method == "POST" else route.fallback())
    page.fill("#message-input", "Hello?")
    page.press("#message-input", "Enter")
    expect(page.locator(STATUS)).to_have_text(detail)
    expect(page.locator("#message-input")).to_be_disabled()
    expect(page.locator("#message-input")).to_have_value("Hello?")
    # As when a check finds the conversation closed, the other user can still
    # be reported when the match ended, but not when they are gone or the
    # session ended
    expect(page.locator(".unmatch-btn")).to_have_count(0)
    if status_code == 403:
        expect(report_button(page, "bob")).to_be_enabled()
    else:
        expect(report_button(page, "bob")).to_have_count(0)
    page.clock.run_for(10 * POLL)
    assert chat_reads(page) == ["0"]


def test_new_messages_scroll_into_view_only_at_the_bottom(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    for number in range(40):
        message(fake, bob, alice, f"message {number}")
    page = open_chat(open_page, alice, "bob")
    messages = page.locator("#message-list")
    expect(page.locator(MESSAGE_TEXTS)).to_have_count(40)
    at_bottom = "list => list.scrollHeight - list.scrollTop - list.clientHeight < 2"
    assert messages.evaluate(at_bottom)

    # Someone reading older messages keeps their place
    messages.evaluate("list => { list.scrollTop = 0; }")
    message(fake, bob, alice, "while reading")
    page.clock.run_for(POLL)
    expect(page.locator(MESSAGE_TEXTS).last).to_have_text("while reading")
    assert messages.evaluate("list => list.scrollTop") == 0

    messages.evaluate("list => { list.scrollTop = list.scrollHeight; }")
    message(fake, bob, alice, "at the bottom")
    page.clock.run_for(POLL)
    expect(page.locator(MESSAGE_TEXTS).last).to_have_text("at the bottom")
    assert messages.evaluate(at_bottom)

    # A message of one's own is always shown
    messages.evaluate("list => { list.scrollTop = 0; }")
    page.fill("#message-input", "my reply")
    page.press("#message-input", "Enter")
    expect(page.locator(MESSAGE_TEXTS).last).to_have_text("my reply")
    assert messages.evaluate(at_bottom)


def test_the_chat_works_with_an_older_copy_of_the_page(fake, open_page, alice, bob):
    # A browser can keep chat.html from before the live updates and still load the new script
    old_page = (main.TEMPLATES_DIR / "chat.html").read_text()
    for added in (' aria-label="Back to matches"', ' aria-hidden="true"', ' role="heading" aria-level="1"',
                  ' aria-label="Message" autocomplete="off"', ' type="button"'):
        assert old_page.count(added) == 1
        old_page = old_page.replace(added, "")
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")

    def serve_old_page(page):
        page.route(lambda url: urlparse(url).path == "/chat",
                   lambda route: route.fulfill(content_type="text/html", body=old_page))

    page = open_chat(open_page, alice, "bob", before_load=serve_old_page)
    texts = page.locator(MESSAGE_TEXTS)
    expect(texts).to_have_text(["Hi Alice"])
    message(fake, bob, alice, "Guitar on Friday?")
    page.clock.run_for(POLL)
    expect(texts).to_have_text(["Hi Alice", "Guitar on Friday?"])
    page.fill("#message-input", "Yes")
    page.press("#message-input", "Enter")
    expect(texts).to_have_text(["Hi Alice", "Guitar on Friday?", "Yes"])
    expect(unmatch_button(page, "bob")).to_be_visible()
    expect(report_button(page, "bob")).to_be_visible()
    assert error_alerts(page) == []


# Unmatching, from the matches page and from the chat
UNMATCH_TEXT = ("You will leave each other's matches and your chat will close for both of you. "
                "You will not see each other in Swipe again.")
MATCH_NAMES = ".match-username"


def unmatch_button(page, username):
    return page.get_by_role("button", name=f"Unmatch {username}", exact=True)


def confirm_unmatch(page, username):
    """Answers the dialog that asks before ending the match with username"""
    dialog = page.get_by_role("alertdialog", name=f"Unmatch {username}?", exact=True)
    expect(dialog).to_have_accessible_description(UNMATCH_TEXT)
    dialog.get_by_role("button", name="Unmatch", exact=True).click()
    expect(dialog).to_have_count(0)


def pairs(fake):
    return sorted(tuple(sorted([row["user1_id"], row["user2_id"]])) for row in fake.rows("matches"))


def fail_unmatches(page, **response):
    """Answers every unmatch with this response, or as if there were no connection"""
    page.route(lambda url: urlparse(url).path == "/api/matches",
               lambda route: route.fallback() if route.request.method != "DELETE"
               else route.fulfill(**response) if response else route.abort())


def hold(page, method, path):
    """Holds the requests of this method to this path, and returns the list they arrive in"""
    held = []
    page.route(lambda url: urlparse(url).path == path,
               lambda route: held.append(route) if route.request.method == method else route.fallback())
    return held


def wait_for(page, held, count=1):
    deadline = time.monotonic() + 10
    while len(held) < count:
        assert time.monotonic() < deadline, "the request did not come"
        page.wait_for_timeout(20)


def second_click(page, locator):
    """Clicks the middle of the element with only the second click of a double click"""
    box = locator.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down(click_count=2)
    page.mouse.up(click_count=2)


def record_unmatches(page):
    unmatches = []
    page.on("request", lambda request: unmatches.append(request.url) if request.method == "DELETE" else None)
    return unmatches


def test_unmatch_from_the_matches_page(fake, open_page, alice, bob, carol):
    matched(fake, alice, bob)
    matched(fake, alice, carol)
    page = open_page(alice, "/matches")
    names = page.locator(MATCH_NAMES)
    expect(names).to_have_text(["carol", "bob"])
    expect(page.locator("#match-count")).to_have_text("(2)")
    assert contrast(unmatch_button(page, "bob")) >= 4.5

    unmatch_button(page, "bob").click()
    dialog = page.get_by_role("alertdialog")
    # The focus starts on the safe choice
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    assert contrast(dialog.get_by_role("button", name="Unmatch", exact=True)) >= 4.5
    # In the middle of the page, although style.css resets every margin
    box = dialog.bounding_box()
    viewport = page.viewport_size
    assert abs(box["x"] + box["width"] / 2 - viewport["width"] / 2) <= 1
    assert abs(box["y"] + box["height"] / 2 - viewport["height"] / 2) <= 1
    confirm_unmatch(page, "bob")

    expect(names).to_have_text(["carol"])
    expect(page.locator("#match-count")).to_have_text("(1)")
    expect(page.get_by_role("status")).to_have_text("You unmatched bob.")
    assert success_alerts(page) == ["You unmatched bob."]
    assert pairs(fake) == [tuple(sorted([alice.id, carol.id]))]
    # The focus goes to the row left in its place, here the one before it
    expect(page.get_by_role("link", name="carol")).to_be_focused()

    unmatch_button(page, "carol").click()
    confirm_unmatch(page, "carol")
    expect(page.locator("#match-container")).to_have_text("No matches for now. Swipe more!")
    expect(page.locator("#match-count")).to_have_text("(0)")
    expect(page.get_by_role("heading", name="Your Matches (0)")).to_be_focused()
    assert fake.rows("matches") == []
    assert error_alerts(page) == []


def test_cancelling_an_unmatch_keeps_the_match(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_page(alice, "/matches")
    unmatches = []
    page.on("request", lambda request: unmatches.append(request.url) if request.method == "DELETE" else None)
    button = unmatch_button(page, "bob")
    dialog = page.get_by_role("alertdialog")
    for cancel in (lambda: dialog.get_by_role("button", name="Cancel").click(),
                   lambda: page.keyboard.press("Escape")):
        button.click()
        expect(dialog).to_be_visible()
        cancel()
        # The dialog leaves the page when the page gets the answer, which it
        # acts on at once. A role locator would stop finding it a little
        # earlier, as soon as it is hidden.
        expect(page.locator("dialog")).to_have_count(0)
        expect(button).to_be_enabled()
        expect(button).to_be_focused()
    expect(page.locator(MATCH_NAMES)).to_have_text(["bob"])
    assert unmatches == []
    assert len(fake.rows("matches")) == 1
    assert page.evaluate("window.shownAlerts") == []


def test_the_matches_page_works_with_the_keyboard(fake, open_page, alice, bob, carol):
    matched(fake, alice, bob)
    matched(fake, alice, carol)
    page = open_page(alice, "/matches")
    expect(page.locator(MATCH_NAMES)).to_have_text(["carol", "bob"])
    expect(page.get_by_role("link", name="bob")).to_have_attribute("href", "/chat?username=bob")

    page.get_by_role("link", name="carol").focus()
    page.keyboard.press("Tab")
    expect(unmatch_button(page, "carol")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="bob")).to_be_focused()
    page.keyboard.press("Tab")
    expect(unmatch_button(page, "bob")).to_be_focused()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("alertdialog", name="Unmatch bob?")
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("button", name="Unmatch", exact=True)).to_be_focused()
    page.keyboard.press("Enter")

    expect(page.locator(MATCH_NAMES)).to_have_text(["carol"])
    expect(page.get_by_role("link", name="carol")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"/chat\?username=carol$"))


def test_a_click_on_a_match_opens_the_chat(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    for target in (".match-item .avatar", MATCH_NAMES):
        page = open_page(alice, "/matches")
        page.click(target)
        expect(page).to_have_url(re.compile(r"/chat\?username=bob$"))
        expect(page.locator("#chat-username")).to_have_text("bob")


def test_unmatching_keeps_the_search(fake, open_page, alice, bob, carol):
    dan = fake.add_user("dan@example.com", "dan")
    for other in (bob, carol, dan):
        matched(fake, alice, other)
    page = open_page(alice, "/matches")
    names = page.locator(MATCH_NAMES)
    expect(names).to_have_text(["dan", "carol", "bob"])
    page.fill("#search-matches", "o")
    expect(page.locator("#match-count")).to_have_text("(2)")

    unmatch_button(page, "carol").click()
    confirm_unmatch(page, "carol")
    expect(names).to_have_text(["dan", "bob"])
    expect(page.locator(".match-item:visible .match-username")).to_have_text(["bob"])
    expect(page.locator("#match-count")).to_have_text("(1)")
    expect(page.get_by_role("link", name="bob")).to_be_focused()
    page.fill("#search-matches", "")
    expect(page.locator(".match-item:visible .match-username")).to_have_text(["dan", "bob"])
    expect(page.locator("#match-count")).to_have_text("(2)")


def test_a_match_that_ended_already_leaves_the_list(fake, api, open_page, alice, bob, carol):
    matched(fake, alice, bob)
    matched(fake, alice, carol)
    page = open_page(alice, "/matches")
    expect(page.locator(MATCH_NAMES)).to_have_text(["carol", "bob"])
    # Bob ends the match while the page is open
    assert api.delete("/api/matches", headers=bob.headers, params={"username": "alice"}).status_code == 200

    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    expect(page.locator(MATCH_NAMES)).to_have_text(["carol"])
    expect(page.get_by_role("status")).to_have_text("You are no longer matched with bob.")
    assert error_alerts(page) == []


@pytest.mark.parametrize("response, message", [
    ({"status": 500, "content_type": "text/plain", "body": "Internal Server Error"},
     "Something went wrong (error 500)"),
    ({}, "The match could not be ended. Check your connection and try again."),
])
def test_an_unmatch_that_fails_keeps_the_match_and_says_why(fake, open_page, alice, bob, response, message):
    matched(fake, alice, bob)
    page = open_page(alice, "/matches")
    fail_unmatches(page, **response)
    button = unmatch_button(page, "bob")
    button.click()
    confirm_unmatch(page, "bob")
    # Screen readers read the error at once
    expect(page.get_by_role("alert")).to_have_text(message)
    expect(page.locator(".alert-error")).to_have_text(message)
    expect(page.get_by_role("status")).to_have_text("")
    expect(page.locator(MATCH_NAMES)).to_have_text(["bob"])
    expect(button).to_be_enabled()
    expect(button).to_be_focused()
    assert len(fake.rows("matches")) == 1


def test_unmatch_from_the_chat(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hi Alice")
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hi Alice"])
    button = unmatch_button(page, "bob")
    assert contrast(button) >= 4.5

    # Escape keeps the chat as it was
    button.click()
    page.keyboard.press("Escape")
    expect(page.locator("dialog")).to_have_count(0)
    expect(button).to_be_enabled()
    expect(button).to_be_focused()
    expect(page.locator("#message-input")).to_be_enabled()

    button.click()
    confirm_unmatch(page, "bob")
    status = page.locator(STATUS)
    expect(status).to_have_text("You unmatched bob.")
    # It is what the user asked for, not an error
    expect(status).not_to_have_class(re.compile(r"\bchat-status-error\b"))
    assert contrast(status) >= 4.5
    expect(page.locator("#message-input")).to_be_disabled()
    expect(page.locator("#send-btn")).to_be_disabled()
    expect(button).to_have_count(0)
    expect(page.get_by_role("link", name="Back to matches")).to_be_focused()
    assert fake.rows("matches") == []
    # The messages shown stay on the page and in the database, and the page stops asking for new ones
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hi Alice"])
    reads = len(chat_reads(page))
    page.clock.run_for(20 * POLL)
    assert len(chat_reads(page)) == reads
    assert [row["content"] for row in fake.rows("messages")] == ["Hi Alice"]
    assert error_alerts(page) == []


def test_an_unmatch_in_the_chat_that_fails_keeps_the_chat_open(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    fail_unmatches(page)
    button = unmatch_button(page, "bob")
    button.click()
    confirm_unmatch(page, "bob")
    expect(page.get_by_role("alert")).to_have_text(
        "The match could not be ended. Check your connection and try again.")
    expect(button).to_be_enabled()
    expect(button).to_be_focused()
    expect(page.locator("#message-input")).to_be_enabled()
    expect(page.locator(STATUS)).to_have_text("")
    assert len(fake.rows("matches")) == 1


def test_the_chat_closes_when_the_other_user_unmatches(fake, api, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    assert api.delete("/api/matches", headers=bob.headers, params={"username": "alice"}).status_code == 200
    page.clock.run_for(POLL)
    expect(page.locator(STATUS)).to_have_text("You can only read conversations with users you have matched with")
    expect(page.locator(".unmatch-btn")).to_have_count(0)
    expect(page.locator("#message-input")).to_be_disabled()


def test_an_unmatch_leaves_the_focus_where_the_user_moved_it(fake, open_page, alice, bob, carol):
    matched(fake, alice, bob)
    matched(fake, alice, carol)
    page = open_page(alice, "/matches")
    held = hold(page, "DELETE", "/api/matches")
    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    wait_for(page, held)
    page.click("#search-matches")
    held[0].fallback()
    expect(page.locator(MATCH_NAMES)).to_have_text(["carol"])
    expect(page.locator("#search-matches")).to_be_focused()


def test_a_failed_unmatch_leaves_the_focus_where_the_user_moved_it(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_page(alice, "/matches")
    held = hold(page, "DELETE", "/api/matches")
    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    wait_for(page, held)
    page.click("#search-matches")
    held[0].abort()
    expect(page.get_by_role("alert")).to_have_text(
        "The match could not be ended. Check your connection and try again.")
    expect(unmatch_button(page, "bob")).to_be_enabled()
    expect(page.locator("#search-matches")).to_be_focused()


def test_a_failed_unmatch_in_the_chat_leaves_the_focus_where_the_user_moved_it(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    held = hold(page, "DELETE", "/api/matches")
    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    wait_for(page, held)
    # The user goes on typing while the unmatch waits for an answer
    page.click("#message-input")
    page.keyboard.type("see you")
    held[0].abort()
    expect(page.get_by_role("alert")).to_have_text(
        "The match could not be ended. Check your connection and try again.")
    expect(page.locator("#message-input")).to_be_focused()
    page.keyboard.type(" soon")
    expect(page.locator("#message-input")).to_have_value("see you soon")
    expect(page.locator("dialog")).to_have_count(0)


def test_the_chat_can_stop_while_the_unmatch_dialog_is_open(fake, api, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    unmatches = record_unmatches(page)
    unmatch_button(page, "bob").click()
    # Bob unmatches first, and the next check finds out
    assert api.delete("/api/matches", headers=bob.headers, params={"username": "alice"}).status_code == 200
    page.clock.run_for(POLL)
    closed = "You can only read conversations with users you have matched with"
    expect(page.locator(STATUS)).to_have_text(closed)
    expect(page.locator(".unmatch-btn")).to_have_count(0)

    page.get_by_role("alertdialog", name="Unmatch bob?").get_by_role("button", name="Unmatch", exact=True).click()
    # The button that opened the dialog is gone, so the focus goes to the way back
    expect(page.get_by_role("link", name="Back to matches")).to_be_focused()
    expect(page.locator(STATUS)).to_have_text(closed)
    assert unmatches == []


def test_an_unmatch_that_fails_after_the_chat_stopped_keeps_the_status(fake, api, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    held = hold(page, "DELETE", "/api/matches")
    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    wait_for(page, held)
    # Bob unmatches too, and the next check finds out before Alice's unmatch gets an answer
    assert api.delete("/api/matches", headers=bob.headers, params={"username": "alice"}).status_code == 200
    page.clock.run_for(POLL)
    closed = "You can only read conversations with users you have matched with"
    expect(page.locator(STATUS)).to_have_text(closed)

    with page.expect_console_message(lambda message: "API Error [DELETE /matches" in message.text):
        held[0].abort()
    page.evaluate("0")
    expect(page.locator(STATUS)).to_have_text(closed)
    assert error_alerts(page) == []
    expect(page.locator(".unmatch-btn")).to_have_count(0)
    expect(page.get_by_role("link", name="Back to matches")).to_be_focused()


def test_a_message_refused_after_an_unmatch_keeps_the_unmatch_status(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    held = hold(page, "POST", "/api/chat")
    page.fill("#message-input", "Bye")
    page.press("#message-input", "Enter")
    wait_for(page, held)
    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    expect(page.locator(STATUS)).to_have_text("You unmatched bob.")

    # The message reaches the server after the unmatch, which refuses it
    with page.expect_console_message(lambda message: "API Error [POST /chat]" in message.text):
        held[0].fallback()
    page.evaluate("0")
    expect(page.locator(STATUS)).to_have_text("You unmatched bob.")
    assert fake.rows("messages") == []


def test_the_second_click_of_a_double_click_does_nothing(fake, open_page, alice, bob, carol):
    matched(fake, alice, bob)
    matched(fake, alice, carol)
    page = open_page(alice, "/matches")
    expect(page.locator(MATCH_NAMES)).to_have_text(["carol", "bob"])
    unmatches = record_unmatches(page)

    # The first click of a double click opened the dialog, and the second one
    # lands on it
    unmatch_button(page, "bob").click()
    dialog = page.get_by_role("alertdialog", name="Unmatch bob?")
    for name in ("Unmatch", "Cancel"):
        second_click(page, dialog.get_by_role("button", name=name, exact=True))
        expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog")).to_have_count(0)

    # The first click closed the dialog, and the second one lands on the row behind it
    for target in (unmatch_button(page, "carol"), page.get_by_role("link", name="carol"),
                   page.locator(".match-item .avatar").first):
        second_click(page, target)
    page.wait_for_timeout(300)
    expect(page.locator("dialog")).to_have_count(0)
    expect(page).to_have_url(re.compile(r"/matches$"))
    assert unmatches == []
    assert len(fake.rows("matches")) == 2

    # The same in the chat
    chat = open_chat(open_page, alice, "bob")
    expect(chat.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    second_click(chat, unmatch_button(chat, "bob"))
    chat.evaluate("0")
    expect(chat.locator("dialog")).to_have_count(0)


def test_a_double_click_on_unmatch_ends_the_match_once_and_stays_on_the_page(fake, open_page, alice):
    names = [f"user{number}" for number in range(9)]
    for name in names:
        matched(fake, alice, fake.add_user(f"{name}@example.com", name))
    page = open_page(alice, "/matches")
    expect(page.locator(MATCH_NAMES)).to_have_count(9)
    unmatches = record_unmatches(page)

    # In the dialog, whose Unmatch button has a row behind it
    unmatch_button(page, "user4").click()
    page.get_by_role("alertdialog").get_by_role("button", name="Unmatch", exact=True).dblclick()
    expect(page.locator(MATCH_NAMES)).to_have_count(8)
    page.wait_for_timeout(300)
    expect(page).to_have_url(re.compile(r"/matches$"))
    assert len(unmatches) == 1
    assert len(fake.rows("matches")) == 8

    # On a phone the dialog's Unmatch button can open over the one clicked
    page.set_viewport_size({"width": 320, "height": 640})
    page.evaluate("window.scrollTo(0, 0)")
    unmatch_button(page, "user8").dblclick()
    expect(page.get_by_role("alertdialog", name="Unmatch user8?")).to_be_visible()
    page.wait_for_timeout(300)
    assert len(unmatches) == 1
    assert len(fake.rows("matches")) == 8


@pytest.mark.parametrize("path, avatar", [("/matches", ".match-item .avatar"), ("/chat?username={name}", "#chat-avatar")])
def test_a_long_name_leaves_room_for_the_buttons_on_a_phone(fake, open_page, alice, path, avatar):
    name = "x" * 80
    matched(fake, alice, fake.add_user("long@example.com", name))
    page = open_page(alice, path.format(name=name))
    page.set_viewport_size({"width": 320, "height": 640})
    buttons = [unmatch_button(page, name)] + ([report_button(page, name)] if path.startswith("/chat") else [])
    for button in buttons:
        expect(button).to_be_visible()
    # Rows on the matches page grow into place, and sizes are only final after that
    page.evaluate("() => Promise.all(document.getAnimations().map((animation) => animation.finished))")
    for button in buttons:
        box = button.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 320
    assert page.evaluate("document.documentElement.scrollWidth") <= 320
    # The name wraps, and the round avatar keeps its shape
    box = page.locator(avatar).bounding_box()
    assert box["width"] == box["height"] >= 40
    if path.startswith("/chat"):
        # Report goes above Unmatch, so the name keeps the room it has next to Unmatch alone
        unmatch_box, report_box = (button.bounding_box() for button in buttons)
        assert report_box["y"] + report_box["height"] <= unmatch_box["y"]
        width = page.locator("#chat-username").bounding_box()["width"]
        page.evaluate("document.querySelector('.report-btn').remove()")
        assert page.locator("#chat-username").bounding_box()["width"] == pytest.approx(width, abs=0.5)


# The matches page shows the last message of each conversation. The times it
# shows depend on the day, the language and the time zone, so the tests set them.
NOW = datetime(2026, 12, 24, 20, 0, tzinfo=timezone.utc)
LONDON = {"locale": "en-GB", "timezone_id": "Europe/London"}
LAST_MESSAGES = ".match-last-message"
LAST_TIMES = ".match-last-time"


def open_matches(open_page, user, **context_options):
    return open_page(user, "/matches", before_load=lambda page: page.clock.install(time=NOW),
                     **{**LONDON, **context_options})


def add_match(fake, user, other, matched_at):
    fake.insert("matches", {"user1_id": min(user.id, other.id), "user2_id": max(user.id, other.id),
                            "created_at": matched_at})


def without_last_messages(monkeypatch):
    """Makes the database one set up with an older schema.sql, whose matches keep no last message"""
    old = fake_supabase.SCHEMA["matches"]
    columns = {name: kind for name, kind in old.columns.items() if name != "last_message_id"}
    monkeypatch.setitem(fake_supabase.SCHEMA, "matches", dataclasses.replace(old, columns=columns))


def test_the_matches_page_shows_the_last_message_of_each_conversation(fake, open_page, alice, bob, carol):
    dan = fake.add_user("dan@example.com", "dan")
    eve = fake.add_user("eve@example.com", "eve")
    add_match(fake, alice, bob, "2026-12-01T10:00:00+00:00")
    add_match(fake, alice, carol, "2026-12-23T18:00:00+00:00")
    add_match(fake, alice, dan, "2026-11-15T10:00:00+00:00")
    add_match(fake, alice, eve, "2025-10-01T10:00:00+00:00")
    message(fake, alice, bob, "Thanks for the Python tips!", "2026-12-20T18:00:00+00:00")
    message(fake, dan, alice, "See you at the library at 6", "2026-12-24T09:30:00.123456+00:00")
    message(fake, eve, alice, "Good luck with the exam", "2025-11-03T10:00:00+00:00")

    page = open_matches(open_page, alice)
    # Most recent conversation first, and a new match without messages counts from when it was made
    expect(page.locator(MATCH_NAMES)).to_have_text(["dan", "carol", "bob", "eve"])
    expect(page.locator(LAST_MESSAGES)).to_have_text(["See you at the library at 6", "No messages yet",
                                                      "You: Thanks for the Python tips!", "Good luck with the exam"])
    # The time for a message from today, the date for older ones, with the year for another year
    times = page.locator(LAST_TIMES)
    expect(times).to_have_text(["09:30", "20 Dec", "3 Nov 2025"])
    expect(times.first).to_have_attribute("datetime", "2026-12-24T09:30:00.123Z")
    # Screen readers read the last message and its time with each name
    for name, description in (("dan", "See you at the library at 6 , sent 09:30"), ("carol", "No messages yet"),
                              ("bob", "You: Thanks for the Python tips! , sent 20 Dec"),
                              ("eve", "Good luck with the exam , sent 3 Nov 2025")):
        expect(page.get_by_role("link", name=name, exact=True)).to_have_accessible_description(description)

    # A space shows between "You:" and the message, once the rows have grown into place
    page.evaluate("() => Promise.all(document.getAnimations().map((animation) => animation.finished))")
    assert page.locator(".match-last-sender").evaluate("""sender => {
        const you = document.createRange();
        you.setStart(sender.firstChild, 0);
        you.setEnd(sender.firstChild, "You:".length);
        return sender.nextElementSibling.getBoundingClientRect().left - you.getBoundingClientRect().right;
    }""") > 2

    # The small grey text is easy to read on the row, also while the pointer is on it
    row = page.locator(".match-item").first
    for locator in (row.locator(LAST_MESSAGES), row.locator(LAST_TIMES)):
        assert contrast(locator) >= 4.5
    row.hover()
    expect(row).to_have_css("background-color", "rgb(245, 245, 245)")
    hover = luminance("rgb(245, 245, 245)")
    for locator in (row.locator(LAST_MESSAGES), row.locator(LAST_TIMES)):
        text = luminance(locator.evaluate("el => getComputedStyle(el).color"))
        assert (hover + 0.05) / (text + 0.05) >= 4.5

    # The search still goes by name
    page.fill("#search-matches", "e")
    expect(page.locator(".match-item:visible .match-username")).to_have_text(["eve"])
    expect(page.locator("#match-count")).to_have_text("(1)")


def test_a_last_message_in_a_right_to_left_script_keeps_its_own_direction(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    hello = "\u0645\u0631\u062d\u0628\u0627!"
    message(fake, alice, bob, hello)
    page = open_page(alice, "/matches")
    text = page.locator(f"{LAST_MESSAGES} [dir=auto]")
    expect(text).to_have_text(hello)
    assert text.evaluate("el => getComputedStyle(el).direction") == "rtl"
    # "You:" still comes first, on the left, once the row has grown into place
    page.evaluate("() => Promise.all(document.getAnimations().map((animation) => animation.finished))")
    sender = page.locator(".match-last-sender")
    assert sender.bounding_box()["x"] + sender.bounding_box()["width"] <= text.bounding_box()["x"] + 1


def test_a_long_last_message_in_a_right_to_left_script_shows_its_start(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    hello, friend = "\u0645\u0631\u062d\u0628\u0627", "\u0635\u062f\u064a\u0642\u064a"
    message(fake, bob, alice, f"{hello} {' '.join([friend] * 30)}")
    page = open_page(alice, "/matches")
    page.set_viewport_size({"width": 360, "height": 640})
    line = page.locator(LAST_MESSAGES)
    expect(line).to_contain_text(hello)
    page.evaluate("() => Promise.all(document.getAnimations().map((animation) => animation.finished))")
    # The text is too long for the row, and its first word, on the right, is not the part cut off
    text = line.locator("[dir=auto]")
    assert text.evaluate("el => el.scrollWidth > el.clientWidth")
    assert line.evaluate("""(line, length) => {
        const text = line.querySelector("[dir=auto]").firstChild;
        const word = document.createRange();
        word.setStart(text, 0);
        word.setEnd(text, length);
        const shown = word.getBoundingClientRect();
        const box = line.getBoundingClientRect();
        return shown.left >= box.left && shown.right <= box.right;
    }""", len(hello))


def test_a_last_message_without_a_time_the_page_can_read_shows_no_time(fake, open_page, alice, bob, carol):
    dan = fake.add_user("dan@example.com", "dan")
    for other in (bob, carol, dan):
        matched(fake, alice, other)
    message(fake, bob, alice, "From long ago", "-infinity")
    message(fake, carol, alice, "From the far future", "infinity")
    fake.update("messages", {"sent_at": None}, id=message(fake, dan, alice, "Without a time")["id"])
    page = open_matches(open_page, alice)
    expect(page.locator(LAST_MESSAGES)).to_have_text(["Without a time", "From the far future", "From long ago"])
    expect(page.locator(LAST_TIMES)).to_have_count(0)
    expect(page.get_by_role("link", name="bob")).to_have_accessible_description("From long ago")


def test_a_last_message_without_text_from_an_older_version_says_so(fake, open_page, alice, bob, carol):
    matched(fake, alice, bob)
    matched(fake, alice, carol)
    message(fake, alice, bob, "")
    message(fake, carol, alice, "  ")
    page = open_page(alice, "/matches")
    expect(page.locator(LAST_MESSAGES)).to_have_text(["Empty message", "You: Empty message"])


def test_the_times_of_last_messages_are_in_the_time_zone_of_the_device(fake, open_page, alice, bob, carol):
    # At 20:00 UTC on 24 December it is 09:00 on 25 December in Auckland, where
    # that day began at 11:00 UTC, and 2026 began at 11:00 UTC on 31 December 2025
    dan = fake.add_user("dan@example.com", "dan")
    for other in (bob, carol, dan):
        add_match(fake, alice, other, "2025-06-01T10:00:00+00:00")
    # 12:30, 10:30 and 11:30 UTC, as a database in another time zone writes them
    message(fake, bob, alice, "Merry Christmas!", "2026-12-25T01:30:00+13:00")
    message(fake, carol, alice, "Good night", "2026-12-24T05:30:00-05:00")
    message(fake, dan, alice, "Happy new year!", "2025-12-31T11:30:15.25+00:00:15")
    page = open_matches(open_page, alice, timezone_id="Pacific/Auckland")
    expect(page.locator(LAST_MESSAGES)).to_have_text(["Merry Christmas!", "Good night", "Happy new year!"])
    expect(page.locator(LAST_TIMES)).to_have_text(["01:30", "24 Dec", "1 Jan"])


def test_the_date_of_a_last_message_takes_no_room_from_the_name_on_a_narrow_phone(fake, open_page, alice):
    for name in ("christopher.robinson", "johnsmith1990", "alice_smith", "bo"):
        other = fake.add_user(f"{name}@example.com", name)
        add_match(fake, alice, other, "2025-06-01T10:00:00+00:00")
        message(fake, other, alice, "Hi", "2025-11-03T10:00:00+00:00")
    page = open_matches(open_page, alice)
    page.set_viewport_size({"width": 320, "height": 640})
    expect(page.locator(MATCH_NAMES)).to_have_text(["bo", "alice_smith", "johnsmith1990", "christopher.robinson"])
    expect(page.locator(LAST_TIMES)).to_have_text(["3 Nov 2025"] * 4)
    page.evaluate("() => Promise.all(document.getAnimations().map((animation) => animation.finished))")

    def name_heights():
        return page.locator(MATCH_NAMES).evaluate_all("names => names.map((name) => name.offsetHeight)")

    boxes = [[row.locator(part).bounding_box() for part in (MATCH_NAMES, LAST_TIMES, ".unmatch-btn")]
             for row in page.locator(".match-item").all()]
    # Next to a short name, and under a longer one that has no room next to it
    name, time, _ = boxes[0]
    assert name["y"] < time["y"] + time["height"] / 2 < name["y"] + name["height"]
    for name, time, _ in boxes[1:]:
        assert time["y"] >= name["y"] + name["height"]
    for _, time, button in boxes:
        assert time["x"] >= 0 and time["x"] + time["width"] <= button["x"]
    heights = name_heights()
    page.evaluate("document.querySelectorAll('.match-last-time').forEach((time) => time.remove())")
    assert heights == name_heights()


def test_the_matches_page_works_without_last_messages(fake, open_page, alice, bob, carol, monkeypatch):
    # A database set up with an older schema.sql gives no last messages until
    # the upgrade, and the page shows the names as before
    without_last_messages(monkeypatch)
    matched(fake, alice, bob)
    matched(fake, alice, carol)
    message(fake, bob, alice, "Hi")
    page = open_page(alice, "/matches")
    expect(page.locator(MATCH_NAMES)).to_have_text(["carol", "bob"])
    expect(page.locator(LAST_MESSAGES)).to_have_count(0)
    expect(page.get_by_role("link", name="bob")).not_to_have_attribute("aria-describedby", re.compile(""))

    # An older server sends only the usernames
    def old_server(page):
        page.route("**/api/matches", lambda route: route.fulfill(json={"usernames": ["bob", "carol"]}))

    page = open_page(alice, "/matches", before_load=old_server)
    expect(page.locator(MATCH_NAMES)).to_have_text(["bob", "carol"])
    expect(page.locator(LAST_MESSAGES)).to_have_count(0)
    unmatch_button(page, "carol").click()
    confirm_unmatch(page, "carol")
    expect(page.locator(MATCH_NAMES)).to_have_text(["bob"])


# Reporting, from the swipe card and from the chat
REASON_LABELS = {"spam": "Spam or scam", "harassment": "Harassment or hate", "inappropriate": "Inappropriate content",
                 "fake_profile": "Fake profile", "other": "Something else"}
REPORT_TEXT = "Your report goes to the people who run SkillSwap, and the person you report is not told about it. "
DETAILS = "More details (optional)"


def report_button(page, username):
    return page.get_by_role("button", name=f"Report {username}", exact=True)


def report_dialog(page, username):
    return page.get_by_role("dialog", name=f"Report {username}", exact=True)


def send_report(page, username, reason, details=""):
    """Answers the dialog that asks why the user reports username"""
    dialog = report_dialog(page, username)
    dialog.get_by_label(REASON_LABELS[reason]).check()
    if details:
        dialog.get_by_label(DETAILS).fill(details)
    dialog.get_by_role("button", name="Send report").click()
    expect(page.locator("dialog")).to_have_count(0)


def saved_reports(fake):
    names = {row["id"]: row["username"] for row in fake.rows("profiles")}
    return [(names.get(row["reporter_id"]), names.get(row["reported_id"]), row["reason"], row["details"])
            for row in fake.rows("reports")]


def record_reports(page):
    sent = []
    page.on("request", lambda request: sent.append(request.post_data_json)
            if urlparse(request.url).path == "/api/reports" else None)
    return sent


def fail_reports(page, **response):
    """Answers every report with this response, or as if there were no connection"""
    page.route(lambda url: urlparse(url).path == "/api/reports",
               lambda route: route.fulfill(**response) if response else route.abort())


def open_swipe_on(open_page, user, other, before_load=None):
    """Opens the swipe page with other on the card, ahead of everyone else"""
    save_profile(user.id, "", teach_skills=[], learn_skills=["Python"])
    save_profile(other.id, "", teach_skills=["Python"], learn_skills=[])
    page = open_page(user, "/swipe", before_load=before_load)
    expect(page.locator("#profile-name")).to_have_text(other.username)
    return page


def test_report_from_the_swipe_card(fake, open_page, alice, bob, carol):
    page = open_swipe_on(open_page, alice, bob)
    sent = record_reports(page)
    button = report_button(page, "bob")
    expect(button).to_be_enabled()
    assert contrast(button) >= 4.5

    button.click()
    dialog = report_dialog(page, "bob")
    expect(dialog).to_have_accessible_description(REPORT_TEXT + "You will not see them in Swipe again.")
    expect(dialog.get_by_role("group", name="Why are you reporting bob?")).to_be_visible()
    expect(dialog.get_by_label("Spam or scam")).to_be_focused()
    assert contrast(dialog.get_by_role("button", name="Send report")) >= 4.5
    # In the middle of the page, although style.css resets every margin
    box = dialog.bounding_box()
    viewport = page.viewport_size
    assert abs(box["x"] + box["width"] / 2 - viewport["width"] / 2) <= 1
    assert abs(box["y"] + box["height"] / 2 - viewport["height"] / 2) <= 1

    # A reason is needed, and the page asks for one without sending anything
    dialog.get_by_label(DETAILS).fill("  Copies someone else's photos  ")
    dialog.get_by_role("button", name="Send report").click()
    reason_error = dialog.get_by_text("Choose why you are reporting them.")
    expect(reason_error).to_be_visible()
    assert contrast(reason_error) >= 4.5
    first = dialog.get_by_label("Spam or scam")
    expect(first).to_be_focused()
    expect(first).to_have_attribute("aria-invalid", "true")
    expect(first).to_have_accessible_description("Choose why you are reporting them.")
    assert sent == []

    send_report(page, "bob", "fake_profile")
    message = "Thanks for reporting bob. You will not see them in Swipe again."
    expect(page.get_by_role("status")).to_have_text(message)
    assert success_alerts(page) == [message]
    expect(page.locator("#profile-name")).to_have_text("carol")
    # The focus goes back to the button, which now reports the next person
    expect(report_button(page, "carol")).to_be_focused()
    assert sent == [{"username": "bob", "reason": "fake_profile", "details": "Copies someone else's photos"}]
    assert saved_reports(fake) == [("alice", "bob", "fake_profile", "Copies someone else's photos")]
    assert [row["direction"] for row in fake.rows("swipes", swiper_id=alice.id, swiped_id=bob.id)] == ["pass"]

    # When nobody is left, the button goes with the card
    report_button(page, "carol").click()
    send_report(page, "carol", "spam")
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")
    expect(page.locator(".report-btn")).to_have_count(0)
    assert len(fake.rows("reports")) == 2
    assert error_alerts(page) == []


def test_report_with_the_keyboard(fake, open_page, alice, bob, carol):
    page = open_swipe_on(open_page, alice, bob)
    report_button(page, "bob").focus()
    page.keyboard.press("Enter")
    dialog = report_dialog(page, "bob")
    expect(dialog.get_by_label("Spam or scam")).to_be_focused()
    # The arrow keys choose a reason
    page.keyboard.press("ArrowDown")
    expect(dialog.get_by_label("Harassment or hate")).to_be_checked()
    page.keyboard.press("Tab")
    expect(dialog.get_by_label(DETAILS)).to_be_focused()
    page.keyboard.type("Rude messages")
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("button", name="Send report")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("dialog")).to_have_count(0)
    expect(page.locator("#profile-name")).to_have_text("carol")
    expect(report_button(page, "carol")).to_be_focused()
    assert saved_reports(fake) == [("alice", "bob", "harassment", "Rude messages")]


def test_cancelling_a_report_sends_nothing(fake, open_page, alice, bob):
    page = open_swipe_on(open_page, alice, bob)
    sent = record_reports(page)
    button = report_button(page, "bob")
    dialog = report_dialog(page, "bob")
    for cancel in (lambda: dialog.get_by_role("button", name="Cancel").click(),
                   lambda: page.keyboard.press("Escape")):
        button.click()
        expect(dialog).to_be_visible()
        dialog.get_by_label("Harassment or hate").check()
        cancel()
        expect(page.locator("dialog")).to_have_count(0)
        expect(button).to_be_focused()
    expect(page.locator("#profile-name")).to_have_text("bob")
    assert sent == []
    assert fake.rows("reports") == []
    assert fake.rows("swipes") == []
    # The card works as before
    page.click("#btn-pass")
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")
    assert [row["direction"] for row in fake.rows("swipes")] == ["pass"]
    assert page.evaluate("window.shownAlerts") == []


@pytest.mark.parametrize("response, message", [
    ({}, "The report could not be sent. Check your connection and try again."),
    ({"status": 503, "json": {"detail": "Sign-in could not be checked. Try again in a moment."}},
     "Sign-in could not be checked. Try again in a moment."),
    ({"status": 500, "content_type": "text/plain", "body": "Internal Server Error"}, "Something went wrong (error 500)"),
])
def test_a_report_that_fails_keeps_the_dialog_and_what_was_written(fake, open_page, alice, bob, response, message):
    page = open_swipe_on(open_page, alice, bob)
    fail_reports(page, **response)
    report_button(page, "bob").click()
    dialog = report_dialog(page, "bob")
    dialog.get_by_label("Inappropriate content").check()
    dialog.get_by_label(DETAILS).fill("Rude bio")
    dialog.get_by_role("button", name="Send report").click()

    failure = dialog.get_by_role("alert")
    expect(failure).to_have_text(message)
    assert contrast(failure) >= 4.5
    expect(dialog.get_by_label("Inappropriate content")).to_be_checked()
    expect(dialog.get_by_label(DETAILS)).to_have_value("Rude bio")
    send = dialog.get_by_role("button", name="Send report")
    expect(send).to_be_enabled()
    expect(send).to_be_focused()
    expect(dialog.get_by_role("button", name="Cancel")).to_be_enabled()
    expect(page.locator("#profile-name")).to_have_text("bob")
    assert fake.rows("reports") == []
    assert error_alerts(page) == []

    # Sending again works once the server answers
    page.unroute_all()
    send.click()
    expect(page.locator("dialog")).to_have_count(0)
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")
    assert saved_reports(fake) == [("alice", "bob", "inappropriate", "Rude bio")]


def test_report_details_over_the_limit_are_refused_in_the_dialog(fake, open_page, alice, bob):
    page = open_swipe_on(open_page, alice, bob)
    sent = record_reports(page)
    report_button(page, "bob").click()
    dialog = report_dialog(page, "bob")
    dialog.get_by_label("Something else").check()
    details = dialog.get_by_label(DETAILS)
    details.fill("\N{GRINNING FACE}" * 1000 + "!")
    dialog.get_by_role("button", name="Send report").click()
    error = "Details can have at most 1,000 characters. These have 1,001."
    expect(dialog.get_by_text(error)).to_be_visible()
    expect(details).to_be_focused()
    expect(details).to_have_attribute("aria-invalid", "true")
    expect(details).to_have_accessible_description(error)
    page.wait_for_timeout(300)
    assert sent == []

    # Characters count as the server counts them, so 1,000 emoji fit
    details.fill("\N{GRINNING FACE}" * 1000)
    dialog.get_by_role("button", name="Send report").click()
    expect(page.locator("dialog")).to_have_count(0)
    assert saved_reports(fake) == [("alice", "bob", "other", "\N{GRINNING FACE}" * 1000)]


def test_a_report_on_its_way_cannot_be_cancelled_or_sent_twice(fake, open_page, alice, bob):
    page = open_swipe_on(open_page, alice, bob)
    held = hold(page, "POST", "/api/reports")
    report_button(page, "bob").click()
    dialog = report_dialog(page, "bob")
    dialog.get_by_label("Spam or scam").check()
    dialog.get_by_role("button", name="Send report").dblclick()
    wait_for(page, held)
    expect(dialog.get_by_role("button", name="Sending...")).to_be_disabled()
    expect(dialog.get_by_role("button", name="Cancel")).to_be_disabled()
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    expect(dialog).to_be_visible()
    held[0].fallback()
    expect(page.locator("dialog")).to_have_count(0)
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")
    page.wait_for_timeout(300)
    assert len(held) == 1
    assert len(fake.rows("reports")) == 1


def close_while_sending(page, dialog, held):
    """Sends the report in the dialog and closes it with Escape before the answer comes"""
    dialog.get_by_label("Spam or scam").check()
    dialog.get_by_role("button", name="Send report").click()
    wait_for(page, held)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    expect(dialog).to_be_visible()
    # A browser lets the page refuse Escape only a few times, and then closes the dialog
    for _ in range(5):
        if page.locator("dialog").count() == 0:
            break
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    expect(page.locator("dialog")).to_have_count(0)


def test_a_report_that_fails_after_the_dialog_closed_says_so(fake, open_page, alice, bob, carol):
    page = open_swipe_on(open_page, alice, bob)
    held = hold(page, "POST", "/api/reports")
    report_button(page, "bob").click()
    close_while_sending(page, report_dialog(page, "bob"), held)
    # The card waits for the answer
    page.click("#btn-like")
    page.wait_for_timeout(600)
    expect(page.locator("#profile-name")).to_have_text("bob")
    held[0].abort()
    expect(page.locator(".alert-error")).to_have_text(
        "The report could not be sent. Check your connection and try again.")
    expect(page.locator("#profile-name")).to_have_text("bob")
    # The card works again, and nothing was saved
    page.click("#btn-pass")
    expect(page.locator("#profile-name")).to_have_text("carol")
    assert fake.rows("reports") == []
    assert [row["direction"] for row in fake.rows("swipes", swiper_id=alice.id)] == ["pass"]


def test_the_second_click_of_a_double_click_never_answers_the_report_dialog(fake, open_page, alice, bob, carol):
    page = open_swipe_on(open_page, alice, bob)
    sent = record_reports(page)
    report_button(page, "bob").click()
    dialog = report_dialog(page, "bob")
    for target in (dialog.get_by_role("button", name="Cancel"), dialog.get_by_role("button", name="Send report"),
                   dialog.get_by_text("Fake profile")):
        second_click(page, target)
        expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Fake profile")).not_to_be_checked()
    expect(dialog.locator(".form-error.show")).to_have_count(0)

    # The first click of a double click on Cancel closed the dialog, and the
    # second one lands on Like behind it
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog")).to_have_count(0)
    second_click(page, page.locator("#btn-like"))
    page.wait_for_timeout(600)
    expect(page.locator("#profile-name")).to_have_text("bob")
    assert fake.rows("swipes", swiper_id=alice.id) == []

    # The same after a report, when the second click lands on Pass. Only that
    # click does nothing, and the next one swipes.
    report_button(page, "bob").click()
    send_report(page, "bob", "spam")
    expect(page.locator("#profile-name")).to_have_text("carol")
    second_click(page, page.locator("#btn-pass"))
    page.wait_for_timeout(600)
    expect(page.locator("#profile-name")).to_have_text("carol")
    page.click("#btn-like")
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")
    assert [(row["swiped_id"], row["direction"]) for row in fake.rows("swipes", swiper_id=alice.id)] == [
        (bob.id, "pass"), (carol.id, "like")]
    assert len(sent) == 1


def test_the_second_click_of_a_double_click_on_the_report_dialog_sends_no_message(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    page.fill("#message-input", "Not ready yet")
    report_button(page, "bob").click()
    expect(report_dialog(page, "bob")).to_be_visible()
    # The first click of a double click on Cancel closes the dialog, and the
    # second one lands on Send behind it, as it can on a phone. Chromium can
    # send that click before the dialog's close event, as here, where both
    # come in one task.
    page.evaluate("""() => {
        const click = (element, detail) => element.dispatchEvent(
            new MouseEvent('click', { bubbles: true, cancelable: true, detail }));
        click([...document.querySelectorAll('dialog button')].find((button) => button.textContent === 'Cancel'), 1);
        click(document.getElementById('send-btn'), 2);
    }""")
    expect(page.locator("dialog")).to_have_count(0)
    page.wait_for_timeout(300)
    assert fake.rows("messages") == []
    expect(page.locator("#message-input")).to_have_value("Not ready yet")
    # The next click sends it
    page.click("#send-btn")
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Not ready yet"])


@pytest.mark.parametrize("button, direction", [("#btn-like", "like"), ("#btn-pass", "pass")])
def test_a_quick_second_click_swipes_the_next_card(fake, open_page, alice, bob, carol, button, direction):
    page = open_swipe_on(open_page, alice, bob)
    # A report dialog opened and closed before changes nothing about it
    report_button(page, "bob").click()
    report_dialog(page, "bob").get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog")).to_have_count(0)
    page.click(button)
    expect(page.locator("#profile-name")).to_have_text("carol")
    # Someone who swipes quickly clicks at the same place soon after the last
    # click, which makes this the second click of a double click
    second_click(page, page.locator(button))
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")
    assert [(row["swiped_id"], row["direction"]) for row in fake.rows("swipes", swiper_id=alice.id)] == [
        (bob.id, direction), (carol.id, direction)]


@pytest.mark.parametrize("arrived", [False, True], ids=["first try lost", "first try saved late"])
def test_a_report_that_gets_no_answer_in_time_can_be_sent_again(fake, open_page, alice, bob, carol, arrived):
    page = open_swipe_on(open_page, alice, bob, before_load=stop_clock)
    held = hold(page, "POST", "/api/reports")
    report_button(page, "bob").click()
    dialog = report_dialog(page, "bob")
    dialog.get_by_label("Harassment or hate").check()
    dialog.get_by_label(DETAILS).fill("Rude messages")
    dialog.get_by_role("button", name="Send report").click()
    wait_for(page, held)
    page.clock.run_for(14999)
    expect(dialog.get_by_role("button", name="Sending...")).to_be_disabled()
    with page.expect_console_message(lambda message: "API Error [POST /reports]" in message.text):
        page.clock.run_for(1)
    expect(dialog.get_by_role("alert")).to_have_text(
        "The report got no answer in time. Send it again to make sure it arrives.")
    send = dialog.get_by_role("button", name="Send report")
    expect(send).to_be_focused()
    expect(dialog.get_by_role("button", name="Cancel")).to_be_enabled()
    expect(dialog.get_by_label("Harassment or hate")).to_be_checked()
    expect(dialog.get_by_label(DETAILS)).to_have_value("Rude messages")

    # The second try gets an answer. When the first one reached the server
    # after all, the answer is 409, which counts as sent too.
    if arrived:
        fake.insert("reports", {"reporter_id": alice.id, "reported_id": bob.id, "reason": "harassment",
                                "details": "Rude messages"})
    send.click()
    wait_for(page, held, 2)
    held[1].fallback()
    expect(page.locator("dialog")).to_have_count(0)
    expect(page.locator("#profile-name")).to_have_text("carol")
    outcome = "You have already reported bob." if arrived else "Thanks for reporting bob."
    assert success_alerts(page) == [f"{outcome} You will not see them in Swipe again."]
    assert saved_reports(fake) == [("alice", "bob", "harassment", "Rude messages")]


def test_a_report_that_gets_no_answer_after_the_dialog_closed_says_so(fake, open_page, alice, bob, carol):
    page = open_swipe_on(open_page, alice, bob, before_load=lambda page: page.clock.install(time=CLOCK_START))
    held = hold(page, "POST", "/api/reports")
    report_button(page, "bob").click()
    close_while_sending(page, report_dialog(page, "bob"), held)
    with page.expect_console_message(lambda message: "API Error [POST /reports]" in message.text):
        page.clock.fast_forward(15000)
    expect(page.locator(".alert-error")).to_have_text(
        "The report got no answer in time. Send it again to make sure it arrives.")
    # The card works again, and nothing was saved
    page.click("#btn-pass")
    expect(page.locator("#profile-name")).to_have_text("carol")
    assert fake.rows("reports") == []


def test_report_from_the_chat(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Send me your password")
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Send me your password"])
    button = report_button(page, "bob")
    assert contrast(button) >= 4.5

    button.click()
    dialog = report_dialog(page, "bob")
    expect(dialog).to_have_accessible_description(
        REPORT_TEXT + "Your match ends, and you will not see each other in Swipe again.")
    send_report(page, "bob", "harassment", "Asked for my password")
    status = page.locator(STATUS)
    expect(status).to_have_text("Thanks for reporting bob. Your match has ended.")
    # It is what the user asked for, not an error
    expect(status).not_to_have_class(re.compile(r"\bchat-status-error\b"))
    expect(page.locator("#message-input")).to_be_disabled()
    expect(page.locator("#send-btn")).to_be_disabled()
    expect(page.locator(".chat-actions button")).to_have_count(0)
    expect(page.get_by_role("link", name="Back to matches")).to_be_focused()
    assert saved_reports(fake) == [("alice", "bob", "harassment", "Asked for my password")]
    assert fake.rows("matches") == []
    # The messages stay on the page and in the database, and the page stops asking for new ones
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Send me your password"])
    reads = len(chat_reads(page))
    page.clock.run_for(20 * POLL)
    assert len(chat_reads(page)) == reads
    assert len(fake.rows("messages")) == 1
    assert error_alerts(page) == []


def test_a_chat_closed_by_the_other_user_can_still_report_them(fake, api, open_page, alice, bob):
    matched(fake, alice, bob)
    message(fake, bob, alice, "You will regret this")
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["You will regret this"])
    assert api.delete("/api/matches", headers=bob.headers, params={"username": "alice"}).status_code == 200
    page.clock.run_for(POLL)
    expect(page.locator(STATUS)).to_have_text("You can only read conversations with users you have matched with")
    expect(unmatch_button(page, "bob")).to_have_count(0)

    report_button(page, "bob").click()
    expect(report_dialog(page, "bob")).to_have_accessible_description(
        REPORT_TEXT + "You will not see them in Swipe again.")
    send_report(page, "bob", "harassment")
    expect(page.locator(STATUS)).to_have_text("Thanks for reporting bob.")
    expect(report_button(page, "bob")).to_have_count(0)
    expect(page.get_by_role("link", name="Back to matches")).to_be_focused()
    assert saved_reports(fake) == [("alice", "bob", "harassment", "")]


def test_a_chat_that_the_user_unmatched_can_still_report(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    expect(page.locator(STATUS)).to_have_text("You unmatched bob.")
    report_button(page, "bob").click()
    send_report(page, "bob", "spam")
    expect(page.locator(STATUS)).to_have_text("Thanks for reporting bob.")
    assert saved_reports(fake) == [("alice", "bob", "spam", "")]


def test_a_repeated_report_counts_as_sent(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    # A report from another tab, which this chat has not checked since
    fake.insert("reports", {"reporter_id": alice.id, "reported_id": bob.id, "reason": "spam"})
    report_button(page, "bob").click()
    send_report(page, "bob", "other")
    expect(page.locator(STATUS)).to_have_text("You have already reported bob. Your match has ended.")
    assert saved_reports(fake) == [("alice", "bob", "spam", "")]
    assert fake.rows("matches") == []
    assert error_alerts(page) == []


def test_report_in_the_chat_waits_for_the_first_answer(fake, open_page, alice, carol):
    # Alice never matched with carol, which only the first answer tells
    reads = {}
    page = open_chat(open_page, alice, "carol",
                     before_load=lambda page: reads.setdefault("held", hold(page, "GET", "/api/chat")))
    wait_for(page, reads["held"])
    button = report_button(page, "carol")
    expect(button).to_be_disabled()
    reads["held"][0].fallback()
    expect(page.locator(STATUS)).to_have_text("You can only read conversations with users you have matched with")
    expect(button).to_be_enabled()
    button.click()
    expect(report_dialog(page, "carol")).to_have_accessible_description(
        REPORT_TEXT + "You will not see them in Swipe again.")
    send_report(page, "carol", "spam")
    expect(page.locator(STATUS)).to_have_text("Thanks for reporting carol.")
    assert saved_reports(fake) == [("alice", "carol", "spam", "")]


@pytest.mark.parametrize("unmatch_first", [True, False], ids=["unmatch saved first", "report saved first"])
def test_an_unmatch_answer_that_comes_after_a_report_keeps_the_report_status(fake, open_page, alice, bob,
                                                                             unmatch_first):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    held = hold(page, "DELETE", "/api/matches")
    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    wait_for(page, held)
    # The server gets the unmatch before the report, or after it, and the page
    # gets the answer to the unmatch last
    answer = held[0].fetch() if unmatch_first else None
    report_button(page, "bob").click()
    send_report(page, "bob", "harassment")
    reported = "Thanks for reporting bob. Your match has ended."
    expect(page.locator(STATUS)).to_have_text(reported)
    if unmatch_first:
        assert answer.status == 200
        held[0].fulfill(response=answer)
        page.wait_for_timeout(300)
    else:
        with page.expect_console_message(lambda message: "API Error [DELETE /matches" in message.text):
            held[0].fallback()
        page.evaluate("0")
    expect(page.locator(STATUS)).to_have_text(reported)
    assert error_alerts(page) == []
    assert fake.rows("matches") == []
    assert saved_reports(fake) == [("alice", "bob", "harassment", "")]


def test_an_unmatch_answer_that_comes_after_a_check_found_the_match_gone_says_so(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    held = hold(page, "DELETE", "/api/matches")
    unmatch_button(page, "bob").click()
    confirm_unmatch(page, "bob")
    wait_for(page, held)
    # The server ends the match, and the next check finds that out before the
    # answer to the unmatch comes. The answer says more than the check.
    answer = held[0].fetch()
    assert answer.status == 200
    page.clock.run_for(POLL)
    expect(page.locator(STATUS)).to_have_text("You can only read conversations with users you have matched with")
    held[0].fulfill(response=answer)
    expect(page.locator(STATUS)).to_have_text("You unmatched bob.")
    expect(report_button(page, "bob")).to_be_enabled()


def test_a_report_still_on_its_way_after_the_dialog_closed_gives_its_answer(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    sent = record_reports(page)
    held = hold(page, "POST", "/api/reports")
    report_button(page, "bob").click()
    close_while_sending(page, report_dialog(page, "bob"), held)
    # The report on its way is the only one
    report_button(page, "bob").click()
    page.wait_for_timeout(300)
    expect(page.locator("dialog")).to_have_count(0)
    held[0].fallback()
    expect(page.locator(STATUS)).to_have_text("Thanks for reporting bob. Your match has ended.")
    expect(page.locator(".chat-actions button")).to_have_count(0)
    assert len(sent) == 1
    assert saved_reports(fake) == [("alice", "bob", "spam", "")]
    assert fake.rows("matches") == []


def test_a_report_dialog_opened_before_the_chat_stopped_still_works(fake, api, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_chat(open_page, alice, "bob")
    expect(page.locator(NOTICE)).to_have_text("No messages yet. Say hello!")
    report_button(page, "bob").click()
    dialog = report_dialog(page, "bob")
    # The other account goes away while the dialog is open
    fake.update("profiles", {"username": "someone-else"}, id=bob.id)
    page.clock.run_for(POLL)
    expect(page.locator(STATUS)).to_have_text("User not found")
    dialog.get_by_label("Spam or scam").check()
    dialog.get_by_role("button", name="Send report").click()
    expect(dialog.get_by_role("alert")).to_have_text("User not found")
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog")).to_have_count(0)
    # The button went when the chat stopped, so the focus goes to the back link
    expect(report_button(page, "bob")).to_have_count(0)
    expect(page.get_by_role("link", name="Back to matches")).to_be_focused()
    assert fake.rows("reports") == []


def open_form(open_page, path, before_load=None):
    """Opens the signup or login page, signed out, once its script handles the form.

    supabase.js fetches /config before it makes the client, and app.js and the
    page script run only after that, which can be after the page has loaded. A
    submit before then is the browser's own and reloads the page. Both scripts
    run in the same task, so showError exists once the page script has run too.
    """
    page = open_page(None, path, before_load=before_load)
    page.wait_for_function("typeof window.showError === 'function'")
    return page


def test_signup_refuses_a_short_username(open_page):
    page = open_form(open_page, "/signup")
    page.fill("#username", "ab")
    page.fill("#email", "ab@example.com")
    page.fill("#password", "secret1")
    page.fill("#confirm-password", "secret1")
    page.click("#signup-form button[type=submit]")
    expect(page.locator("#username-error")).to_have_text("Username must be at least 3 characters long")
    expect(page.locator("#password-error")).to_have_text("")
    calls = page.evaluate("window.supabaseStubCalls.map(call => call.name)")
    assert "signUp" not in calls


SIGNUP_BUTTON = "#signup-form button[type=submit]"
CONFIRM_TEXT = ("Check your inbox at newcomer@example.com for a link to confirm your address, then log in. "
                "If you already have an account with this address, log in instead.")


def fill_signup(page, username, email="newcomer@example.com", password="secret1"):
    page.fill("#username", username)
    page.fill("#email", email)
    page.fill("#password", password)
    page.fill("#confirm-password", password)


def signups(page):
    return [call for call in page.evaluate("window.supabaseStubCalls") if call["name"] == "signUp"]


def luminance(css_color):
    """Relative luminance of a computed CSS colour, a see-through one taken over the white card"""
    numbers = [float(number) for number in re.findall(r"[\d.]+", css_color)]
    alpha = numbers[3] if len(numbers) > 3 else 1.0
    channels = [(alpha * value + (1 - alpha) * 255) / 255 for value in numbers[:3]]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(locator):
    """Contrast ratio of an element's text with its background, as WCAG defines it"""
    colours = locator.evaluate("el => [getComputedStyle(el).color, getComputedStyle(el).backgroundColor]")
    lighter, darker = sorted(map(luminance, colours), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_signup_asks_to_confirm_the_email_address(open_page):
    page = open_form(open_page, "/signup")
    page.evaluate("window.supabaseStubSignUp = {}")
    fill_signup(page, "Newcomer")
    page.click(SIGNUP_BUTTON)
    notice = page.locator("#signup-confirm")
    expect(notice).to_have_text(CONFIRM_TEXT)
    expect(notice).to_be_visible()
    expect(page.locator("#signup-form")).to_be_hidden()
    # The notice takes the focus from the hidden form, so screen readers read it
    expect(notice).to_be_focused()
    expect(notice).to_have_role("status")
    assert contrast(notice) >= 4.5
    assert signups(page) == [{"name": "signUp", "email": "newcomer@example.com", "username": "newcomer"}]
    # The page used to announce the account and move on after a second, to a
    # page that needs a session and sent the user to the login page
    page.wait_for_timeout(1500)
    expect(page).to_have_url(re.compile(r"/signup$"))
    assert page.evaluate("window.shownAlerts") == []


def test_signup_works_with_an_older_copy_of_the_page(open_page):
    # A browser can keep signup.html from before the notice and still load the new script
    old_page = (main.TEMPLATES_DIR / "signup.html").read_text().replace(
        '<p class="form-notice hidden" id="signup-confirm" role="status" tabindex="-1"></p>', "")
    assert "signup-confirm" not in old_page

    def serve_old_page(page):
        page.route(lambda url: urlparse(url).path == "/signup",
                   lambda route: route.fulfill(content_type="text/html", body=old_page))

    page = open_form(open_page, "/signup", before_load=serve_old_page)
    page.evaluate("window.supabaseStubSignUp = {}")
    fill_signup(page, "newcomer")
    page.click(SIGNUP_BUTTON)
    notice = page.locator("#signup-confirm")
    expect(notice).to_have_text(CONFIRM_TEXT)
    expect(notice).to_be_visible()
    expect(page.locator("#signup-form")).to_be_hidden()
    expect(notice).to_be_focused()
    expect(notice).to_have_role("status")
    assert error_alerts(page) == []


def test_signup_that_signs_the_user_in_goes_on_to_profile_setup(fake, open_page):
    # Supabase signs the user in at once when the project does not ask for a
    # confirmation, and its trigger has made the profile by then
    newcomer = fake.add_user("newcomer@example.com", "newcomer")
    page = open_form(open_page, "/signup")
    page.evaluate(f"window.supabaseStubSignUp = {{ token: {newcomer.token!r} }}")
    fill_signup(page, "newcomer")
    page.click(SIGNUP_BUTTON)
    expect(page).to_have_url(re.compile(r"/profile-setup$"))
    expect(page.locator("#bio")).to_have_value("")


def test_signup_says_when_the_username_is_taken(open_page):
    # The profile trigger fails when someone already has the username, and
    # Supabase only says that the database refused the new account
    page = open_form(open_page, "/signup")
    page.evaluate("window.supabaseStubSignUp = { error: 'Database error saving new user' }")
    fill_signup(page, "newcomer")
    page.click(SIGNUP_BUTTON)
    message = "That username is taken or cannot be used. Please choose another one"
    expect(page.locator("#username-error")).to_have_text(message)
    expect(page.locator(SIGNUP_BUTTON)).to_be_enabled()
    assert error_alerts(page) == []
    # The focus goes to the field to change, and screen readers read the message with it
    username = page.locator("#username")
    expect(username).to_be_focused()
    expect(username).to_have_attribute("aria-invalid", "true")
    expect(username).to_have_accessible_description(message)

    page.evaluate("window.supabaseStubSignUp = {}")
    page.fill("#username", "newcomer2")
    page.click(SIGNUP_BUTTON)
    expect(page.locator("#signup-confirm")).to_be_visible()
    expect(username).not_to_have_attribute("aria-invalid", "true")
    expect(username).to_have_accessible_description("")
    assert [call["username"] for call in signups(page)] == ["newcomer", "newcomer2"]


def test_other_signup_errors_are_shown_and_the_form_can_be_sent_again(open_page):
    page = open_form(open_page, "/signup")
    # The delay lets the browser take the focus from the disabled button, as a real request does
    page.evaluate("window.supabaseStubSignUp = { error: 'Email rate limit exceeded', delay: 200 }")
    fill_signup(page, "newcomer")
    page.click(SIGNUP_BUTTON)
    expect(page.locator(".alert-error")).to_have_text("Email rate limit exceeded")
    expect(page.locator("#username-error")).to_be_hidden()
    expect(page.locator(SIGNUP_BUTTON)).to_be_enabled()
    # The button lost the focus while it was disabled and gets it back
    expect(page.locator(SIGNUP_BUTTON)).to_be_focused()

    page.evaluate("window.supabaseStubSignUp = {}")
    page.click(SIGNUP_BUTTON)
    expect(page.locator("#signup-confirm")).to_be_visible()
    assert len(signups(page)) == 2


def test_a_double_click_signs_up_once(open_page):
    page = open_form(open_page, "/signup")
    page.evaluate("window.supabaseStubSignUp = { delay: 500 }")
    fill_signup(page, "newcomer")
    page.dblclick(SIGNUP_BUTTON)
    expect(page.locator(SIGNUP_BUTTON)).to_be_disabled()
    expect(page.locator("#signup-confirm")).to_be_visible()
    assert len(signups(page)) == 1


def test_login_errors_are_read_with_their_fields(open_page):
    page = open_form(open_page, "/login")
    email, password = page.locator("#email"), page.locator("#password")
    page.click("#login-form button[type=submit]")
    expect(email).to_have_accessible_description("Please enter your email")
    expect(email).to_have_attribute("aria-invalid", "true")
    expect(password).to_have_accessible_description("Please enter your password")

    page.fill("#email", "someone@example.com")
    page.click("#login-form button[type=submit]")
    expect(email).to_have_accessible_description("")
    expect(email).not_to_have_attribute("aria-invalid", "true")
    expect(password).to_have_attribute("aria-invalid", "true")
    assert "signInWithPassword" not in [call["name"] for call in page.evaluate("window.supabaseStubCalls")]


@pytest.mark.parametrize("status, content_type, body, message", [
    (500, "text/plain", "Internal Server Error", "Something went wrong (error 500)"),
    (422, "application/json", '{"detail": [{"loc": ["body", "direction"], "msg": "Field required"}]}',
     "Field required"),
    (409, "application/json", '{"detail": "You have already swiped on this user"}',
     "You have already swiped on this user"),
    (422, "application/json", '{"detail": [null]}', "Something went wrong (error 422)"),
    # A body over the size limit, which the server answers in plain text, or in
    # JSON when the body came in chunks
    (413, "text/plain", "Content Too Large", "This is too long to send. Shorten it and try again."),
    (413, "application/json", '{"detail": "Content Too Large"}', "This is too long to send. Shorten it and try again."),
])
def test_failed_requests_show_the_server_message(fake, open_page, alice, bob, status, content_type, body, message):
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")
    page.route("**/api/swipe", lambda route: route.fulfill(status=status, content_type=content_type, body=body)
               if route.request.method == "POST" else route.fallback())
    page.click("#btn-pass")
    expect(page.locator(".alert-error")).to_have_text(message)


def test_profile_setup_keeps_to_the_limits(fake, open_page, alice):
    # A profile saved before the limits can be over them
    teach = [f"Skill {number}" for number in range(main.MAX_SKILLS)]
    learn = [f"Topic {number}" for number in range(main.MAX_SKILLS + 1)]
    long_bio = "x" * (main.MAX_BIO_LENGTH + 200)
    save_profile(alice.id, long_bio, teach_skills=teach, learn_skills=learn)
    page = open_page(alice, "/profile-setup")
    teach_tags = page.locator("#teach-skills-container .skill-tag")
    expect(teach_tags).to_have_count(main.MAX_SKILLS)
    bio = page.locator("#bio")
    expect(bio).to_have_value(long_bio)

    # A full list takes no more skills
    page.fill("#teach-skill-input", "One more")
    page.click("#add-teach-btn")
    expect(page.locator(".alert-error")).to_have_text("You can list at most 50 skills to teach")
    expect(teach_tags).to_have_count(main.MAX_SKILLS)
    expect(page.locator("#teach-skill-input")).to_have_value("One more")
    page.fill("#teach-skill-input", "")

    # The bio says how long it is, next to the field, and nothing is sent
    page.click("#save-btn")
    expect(page.locator("#bio-error")).to_have_text("A bio can have at most 1,000 characters. Yours has 1,200.")
    expect(bio).to_be_focused()
    expect(bio).to_have_attribute("aria-invalid", "true")
    expect(bio).to_have_accessible_description("A bio can have at most 1,000 characters. Yours has 1,200.")

    # An emoji counts as one character, as on the server. The server then
    # refuses the list that is too long.
    emoji = "\N{GRINNING FACE}" * main.MAX_BIO_LENGTH
    bio.fill(emoji)
    page.click("#save-btn")
    expect(page.locator(".alert-error")).to_have_text("You can list at most 50 skills to learn")
    expect(page.locator("#bio-error")).to_be_hidden()
    expect(bio).not_to_have_attribute("aria-invalid", "true")
    expect(page).to_have_url(re.compile(r"/profile-setup$"))
    assert fake.rows("profiles", id=alice.id)[0]["bio"] == long_bio

    page.click('#learn-skills-container .tag-remove[data-skill="Topic 50"]')
    page.click("#save-btn")
    expect(page.locator(".alert-success")).to_have_text("Profile saved!")
    expect(page).to_have_url(re.compile(r"/swipe$"))
    profile = get_profile(alice.id)
    assert (profile["bio"], profile["teach_skills"], profile["learn_skills"]) == (emoji, teach, learn[:-1])


TEACH_INPUT, LEARN_INPUT = "#teach-skill-input", "#learn-skill-input"
TEACH_TAGS, LEARN_TAGS = "#teach-skills-container .skill-tag", "#learn-skills-container .skill-tag"


def open_profile_setup(open_page, user, before_load=None, **context_options):
    """Opens the profile setup page and waits until it has the user's profile.

    The script turns the buttons off before it asks for the profile, and on
    again once the profile is on the page.
    """
    asked = []

    def prepare(page):
        page.on("request", lambda request: asked.append(request)
                if urlparse(request.url).path == "/api/profile" else None)
        if before_load is not None:
            before_load(page)

    page = open_page(user, "/profile-setup", before_load=prepare, **context_options)
    wait_for(page, asked)
    expect(page.locator("#save-btn")).to_be_enabled()
    return page


def record_saves(page):
    """Returns a list that gets the body of every profile the page sends to be saved."""
    saves = []
    page.on("request", lambda request: saves.append(request.post_data_json)
            if request.method == "POST" and urlparse(request.url).path == "/api/profile" else None)
    return saves


def saved_profile(user):
    profile = get_profile(user.id)
    return profile["bio"], profile["teach_skills"], profile["learn_skills"]


def test_enter_adds_a_skill_and_stays_on_the_page(open_page, alice):
    # Enter once saved the profile without the skill and went on to the swipe page
    save_profile(alice.id, "Hi", teach_skills=["Python"], learn_skills=[])
    page = open_profile_setup(open_page, alice)
    saves = record_saves(page)
    page.fill(TEACH_INPUT, " Chess ")
    page.press(TEACH_INPUT, "Enter")
    expect(page.locator(TEACH_TAGS)).to_have_text(["Python \u00d7", "Chess \u00d7"])
    expect(page.locator(TEACH_INPUT)).to_have_value("")
    expect(page.locator(TEACH_INPUT)).to_be_focused()
    expect(page.locator("[role=status]")).to_have_text("Chess added")
    page.press(TEACH_INPUT, "Enter")
    page.fill(LEARN_INPUT, "Guitar")
    page.press(LEARN_INPUT, "Enter")
    page.fill(LEARN_INPUT, "Piano")
    page.click("#add-learn-btn")
    expect(page.locator(LEARN_TAGS)).to_have_text(["Guitar \u00d7", "Piano \u00d7"])
    expect(page.locator(LEARN_INPUT)).to_be_focused()
    expect(page.locator(TEACH_TAGS)).to_have_count(2)
    assert saves == []
    assert urlparse(page.url).path == "/profile-setup"

    page.click("#save-btn")
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == ("Hi", ["Python", "Chess"], ["Guitar", "Piano"])


def test_enter_that_ends_a_word_of_an_input_method_adds_nothing(open_page, alice):
    page = open_profile_setup(open_page, alice)
    page.fill(TEACH_INPUT, "\u5c06\u68cb")
    # Chromium and Firefox say that a word is being written, and Safari sends
    # the key code 229 once it has ended
    for details in ({"key": "Enter", "isComposing": True}, {"key": "Enter", "keyCode": 229}):
        page.dispatch_event(TEACH_INPUT, "keydown", details)
    expect(page.locator(TEACH_TAGS)).to_have_count(0)
    expect(page.locator(TEACH_INPUT)).to_have_value("\u5c06\u68cb")
    page.press(TEACH_INPUT, "Enter")
    expect(page.locator(TEACH_TAGS)).to_have_count(1)


def test_a_skill_that_is_still_in_its_field_is_saved_too(open_page, alice):
    names = [f"Skill {number}" for number in range(main.MAX_SKILLS)]
    save_profile(alice.id, "", teach_skills=["Python"], learn_skills=names)
    page = open_profile_setup(open_page, alice)
    saves = record_saves(page)
    page.fill(TEACH_INPUT, "Chess")
    page.fill(LEARN_INPUT, "One more")
    page.click("#save-btn")
    # There is no room for the second one, so nothing is saved and it stays
    expect(page.locator(".alert-error")).to_have_text("You can list at most 50 skills to learn")
    expect(page.locator(LEARN_INPUT)).to_have_value("One more")
    expect(page.locator(LEARN_INPUT)).to_be_focused()
    assert saves == []

    # A skill that is in the list already needs no room
    page.fill(LEARN_INPUT, "Skill 3")
    page.click("#save-btn")
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == ("", ["Python", "Chess"], names)
    assert len(saves) == 1


def test_a_skill_is_listed_once_and_can_be_removed_with_the_keyboard(open_page, alice):
    save_profile(alice.id, "", teach_skills=["Python", "Go", "Chess"], learn_skills=[])
    page = open_profile_setup(open_page, alice)
    status = page.locator("[role=status]")
    page.fill(TEACH_INPUT, "Go")
    page.click("#add-teach-btn")
    expect(page.locator(".alert-toast")).to_have_text("Go is already in this list")
    expect(status).to_have_text("Go is already in this list")
    expect(page.locator(TEACH_INPUT)).to_have_value("")
    expect(page.locator(TEACH_TAGS)).to_have_count(3)
    # Capitals and spaces make no other skill, and the page names the one in the list
    page.fill(TEACH_INPUT, " cHESS ")
    page.press(TEACH_INPUT, "Enter")
    expect(status).to_have_text("Chess is already in this list")
    expect(page.locator(TEACH_INPUT)).to_have_value("")
    expect(page.locator(TEACH_TAGS)).to_have_text(["Python \u00d7", "Go \u00d7", "Chess \u00d7"])

    # The focus goes to the tag that takes the place of the removed one, then
    # to the last one, then to the Add button
    def remove(name):
        return page.get_by_role("button", name=f"Remove {name}", exact=True)

    remove("Go").focus()
    page.keyboard.press("Enter")
    expect(remove("Chess")).to_be_focused()
    expect(status).to_have_text("Go removed")
    page.keyboard.press("Enter")
    expect(remove("Python")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(TEACH_TAGS)).to_have_count(0)
    expect(page.locator("#add-teach-btn")).to_be_focused()


def test_an_empty_skill_field_adds_nothing(open_page, alice):
    # Older versions could save a blank name
    save_profile(alice.id, "", teach_skills=[" ", "Go"], learn_skills=[])
    page = open_profile_setup(open_page, alice)
    page.press(TEACH_INPUT, "Enter")
    page.fill(TEACH_INPUT, "  ")
    page.click("#add-teach-btn")
    expect(page.locator(TEACH_TAGS)).to_have_count(2)
    expect(page.locator("[role=status]")).to_have_text("")
    assert page.evaluate("window.shownAlerts") == []


def test_the_fields_of_the_profile_have_names(open_page, alice):
    page = open_profile_setup(open_page, alice)
    for selector, name in {TEACH_INPUT: "Skills I Can Teach", LEARN_INPUT: "Skills I Want to Learn",
                           "#add-teach-btn": "Add a skill I can teach", "#add-learn-btn": "Add a skill I want to learn",
                           "#bio": "Bio"}.items():
        expect(page.locator(selector)).to_have_accessible_name(name)


def test_a_double_click_saves_the_profile_once(open_page, alice):
    page = open_profile_setup(open_page, alice)
    held = hold(page, "POST", "/api/profile")
    page.fill("#bio", "Hello")
    page.dblclick("#save-btn")
    wait_for(page, held)
    button = page.locator("#save-btn")
    expect(button).to_be_disabled()
    expect(button).to_have_text("Saving...")
    # The page moves on when the answer comes, so nothing can be changed now
    page.focus("#bio")
    expect(page.locator("#bio")).not_to_be_focused()
    page.wait_for_timeout(200)
    assert len(held) == 1
    held[0].fallback()
    expect(page.locator(".alert-success")).to_have_text("Profile saved!")
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == ("Hello", [], [])


@pytest.mark.parametrize("response, message", [
    ({"status": 500, "content_type": "text/plain", "body": "Internal Server Error"},
     "Something went wrong (error 500)"),
    (None, "Your profile could not be saved. Check your connection and try again."),
], ids=["server error", "no connection"])
def test_a_profile_that_is_not_saved_can_be_saved_again(open_page, alice, response, message):
    page = open_profile_setup(open_page, alice)
    held = hold(page, "POST", "/api/profile")
    page.fill("#bio", "Hello")
    page.fill(TEACH_INPUT, "Chess")
    page.focus("#save-btn")
    page.keyboard.press("Enter")
    wait_for(page, held)
    # Long enough for the browser to take the focus off the disabled button
    page.wait_for_timeout(100)
    held[0].fulfill(**response) if response else held[0].abort()
    expect(page.locator(".alert-error")).to_have_text(message)
    button = page.locator("#save-btn")
    expect(button).to_be_enabled()
    expect(button).to_have_text("Save and Start Swiping")
    expect(button).to_be_focused()
    expect(page.locator("#bio")).to_have_value("Hello")
    expect(page.locator(TEACH_TAGS)).to_have_text(["Chess \u00d7"])

    page.keyboard.press("Enter")
    wait_for(page, held, 2)
    held[1].fallback()
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == ("Hello", ["Chess"], [])


def test_a_save_that_gets_no_answer_in_time_can_be_sent_again(open_page, alice):
    page = open_profile_setup(open_page, alice, before_load=stop_clock)
    held = hold(page, "POST", "/api/profile")
    page.fill("#bio", "Hello")
    page.click("#save-btn")
    wait_for(page, held)
    page.clock.run_for(14999)
    expect(page.locator("#save-btn")).to_have_text("Saving...")
    with page.expect_console_message(lambda message: "API Error [POST /profile]" in message.text):
        page.clock.run_for(1)
    expect(page.locator(".alert-error")).to_have_text(
        "There was no answer in time. Save again to make sure that your profile is saved.")
    expect(page.locator("#bio")).to_have_value("Hello")
    page.click("#save-btn")
    wait_for(page, held, 2)
    held[1].fallback()
    expect(page.locator(".alert-success")).to_have_text("Profile saved!")
    page.clock.run_for(1000)
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == ("Hello", [], [])


def come_back(page):
    """Sends the page the event it gets when Back shows it again as it was left.

    Browsers can keep a page for that, which Playwright turns off.
    """
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")


def test_the_profile_can_be_changed_again_after_going_back_to_it(open_page, alice):
    page = open_profile_setup(open_page, alice, before_load=stop_clock)
    moves = []
    # A 204 answer keeps the page in place when it moves on to the swipe page
    page.route("**/swipe", lambda route: (moves.append(route), route.fulfill(status=204)))
    button = page.locator("#save-btn")

    # The user follows a link before the page moves on, and comes back to it
    page.click("#save-btn")
    expect(page.locator(".alert-success")).to_have_text("Profile saved!")
    expect(button).to_be_disabled()
    come_back(page)
    expect(button).to_be_enabled()
    expect(button).to_have_text("Save and Start Swiping")
    page.fill("#bio", "Hello")
    page.clock.run_for(5000)
    page.wait_for_timeout(100)
    assert moves == []

    # The page moves on, and the user comes back
    page.click("#save-btn")
    expect(page.locator(".alert-success")).to_have_text("Profile saved!")
    page.clock.run_for(1000)
    wait_for(page, moves)
    come_back(page)
    expect(button).to_be_enabled()
    page.click("#bio")
    expect(page.locator("#bio")).to_be_focused()
    assert saved_profile(alice) == ("Hello", [], [])


def test_a_slow_picture_does_not_keep_the_page_after_a_save(open_page, alice):
    # The event that Back sends also comes when a new page has loaded with all
    # its pictures, which can be after a save
    save_profile(alice.id, "Hi", teach_skills=["Python"], learn_skills=[])
    page = open_profile_setup(open_page, alice, before_load=stop_clock)
    pictures = hold(page, "GET", "/static/logo.png")
    page.goto("/profile-setup", wait_until="commit")
    expect(page.locator(TEACH_TAGS)).to_have_count(1)
    page.click("#save-btn")
    expect(page.locator(".alert-success")).to_have_text("Profile saved!")
    wait_for(page, pictures)
    pictures[0].fallback()
    page.wait_for_load_state("load")
    page.clock.run_for(1000)
    expect(page).to_have_url(re.compile(r"/swipe$"))


def test_a_save_on_its_way_goes_on_when_the_user_comes_back(open_page, alice):
    page = open_profile_setup(open_page, alice, before_load=stop_clock)
    held = hold(page, "POST", "/api/profile")
    button = page.locator("#save-btn")
    # The second time after a save that worked
    for count, bio in enumerate(["Hello", "Hello again"], 1):
        page.fill("#bio", bio)
        page.click("#save-btn")
        wait_for(page, held, count)
        come_back(page)
        # The page moves on when the answer comes, and would lose what is typed now
        expect(button).to_be_disabled()
        expect(button).to_have_text("Saving...")
        held[count - 1].fallback()
        expect(page.locator(".alert-success")).to_have_text("Profile saved!")
        if count == 1:
            come_back(page)
            expect(button).to_be_enabled()
            page.clock.run_for(5000)
    page.clock.run_for(1000)
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == ("Hello again", [], [])


def test_going_back_to_the_form_shows_the_saved_profile(open_page, alice):
    # A browser that opens a page again on Back puts old text back into its
    # fields. An old bio would look like one written before the page was ready.
    save_profile(alice.id, "Hi", teach_skills=["Python"], learn_skills=[])
    page = open_profile_setup(open_page, alice)
    page.fill("#bio", "Hi there")
    page.fill(LEARN_INPUT, "Dra")
    page.fill(TEACH_INPUT, "Che")
    page.goto("/profile")
    page.go_back()
    expect(page.locator(TEACH_TAGS)).to_have_text(["Python \u00d7"])
    expect(page.locator("#bio")).to_have_value("Hi")
    expect(page.locator(LEARN_INPUT)).to_have_value("Dra")
    expect(page.locator(TEACH_INPUT)).to_have_value("Che")


@pytest.mark.parametrize("saved, shown", [
    ("", "I teach chess"),
    ("I am Alice", "I am Alice\nI teach chess"),
    ("I teach chess", "I teach chess"),
], ids=["no bio", "another bio", "the same bio"])
def test_nothing_typed_before_the_profile_has_loaded_is_lost(open_page, alice, saved, shown):
    save_profile(alice.id, saved, teach_skills=["Python"], learn_skills=[])
    requests = []

    def hold_the_start(page):
        # supabase.js asks for /config before the scripts of the page run
        requests.extend([hold(page, "GET", "/config"), hold(page, "GET", "/api/profile")])

    page = open_page(alice, "/profile-setup", before_load=hold_the_start)
    config, profile = requests
    wait_for(page, config)
    loads = []
    page.on("framenavigated", lambda frame: loads.append(frame.url))
    page.fill("#bio", "I teach chess")
    page.click("#save-btn")
    page.fill(TEACH_INPUT, "Chess")
    page.press(TEACH_INPUT, "Enter")
    config[0].fallback()
    wait_for(page, profile)
    # The scripts run now, and the page waits for the profile
    for button in ("#save-btn", "#add-teach-btn", "#add-learn-btn"):
        expect(page.locator(button)).to_be_disabled()
    page.press(TEACH_INPUT, "Enter")
    page.fill(LEARN_INPUT, "Piano")
    profile[0].fallback()
    expect(page.locator("#save-btn")).to_be_enabled()
    expect(page.locator("#bio")).to_have_value(shown)
    expect(page.locator(TEACH_INPUT)).to_have_value("Chess")
    assert loads == []
    page.click("#save-btn")
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == (shown, ["Python", "Chess"], ["Piano"])


def test_profile_setup_works_with_an_older_copy_of_the_page(open_page, alice, skills_of_others):
    # A browser can keep profile-setup.html from before Save became a plain
    # button, and the field and its Add button one row, and still load the new
    # script
    old_page = (main.TEMPLATES_DIR / "profile-setup.html").read_text()
    for new, old, count in [('<button type="button" id="save-btn"', '<button type="submit" id="save-btn"', 1),
                            ('<div class="skill-entry">', "", 2),
                            ('Add</button>\n          </div>', "Add</button>", 2)]:
        assert old_page.count(new) == count
        old_page = old_page.replace(new, old)

    def serve_old_page(page):
        page.route(lambda url: urlparse(url).path == "/profile-setup",
                   lambda route: route.fulfill(content_type="text/html", body=old_page))

    page = open_profile_setup(open_page, alice, before_load=serve_old_page)
    page.fill(TEACH_INPUT, "Rowing")
    page.press(TEACH_INPUT, "Enter")
    expect(page.locator(TEACH_TAGS)).to_have_count(2)
    page.fill(LEARN_INPUT, "gui")
    options(page).first.click()
    expect(page.locator(LEARN_TAGS)).to_have_text(["Guitar \u00d7"])
    # Neither Enter nor a save that is refused sends the form itself, which would reload the page
    page.fill("#bio", "x" * (main.MAX_BIO_LENGTH + 1))
    page.click("#save-btn")
    expect(page.locator("#bio-error")).to_contain_text("Yours has 1,001.")
    page.wait_for_timeout(100)
    expect(page.locator(TEACH_TAGS)).to_have_count(2)
    page.fill("#bio", "")
    page.click("#save-btn")
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == ("", ["Chess", "Rowing"], ["Guitar"])


@pytest.fixture
def skills_of_others(alice, bob, carol):
    """The lists that alice's suggestions come from, and hers"""
    save_profile(alice.id, "", teach_skills=["Chess"], learn_skills=[])
    save_profile(bob.id, "", teach_skills=["Guitar", "Bass Guitar"], learn_skills=["German"])
    save_profile(carol.id, "", teach_skills=["guitar"], learn_skills=["Gym", "German", "chess"])


SKILLS_API = "/api/skills"


def options(page):
    """The suggestions that are shown"""
    return page.get_by_role("option")


def expect_active(page, field, name):
    """Expects the suggestion with this name, or none, to be the one that Enter picks in this field."""
    selected = page.get_by_role("option", selected=True)
    if name is None:
        expect(selected).to_have_count(0)
        assert page.get_attribute(field, "aria-activedescendant") is None
    else:
        expect(selected).to_contain_text(name)
        expect(selected).to_be_in_viewport(ratio=1)
        expect(page.locator(field)).to_have_attribute("aria-activedescendant", selected.get_attribute("id"))


def test_a_skill_field_suggests_skills_from_the_lists_of_others(open_page, alice, skills_of_others):
    page = open_profile_setup(open_page, alice)
    status = page.locator("[role=status]")
    teach = page.get_by_role("combobox", name="Skills I Can Teach")
    learn = page.get_by_role("combobox", name="Skills I Want to Learn")
    expect(teach).to_have_attribute("aria-expanded", "false")
    # The browser has a list of its own, of what was typed there before
    expect(teach).to_have_attribute("autocomplete", "off")
    page.fill(TEACH_INPUT, "g")
    expect(options(page)).to_have_text(
        ["German 2 people want to learn it", "Gym 1 person wants to learn it", "Guitar", "Bass Guitar"])
    expect(teach).to_have_attribute("aria-expanded", "true")
    # Names in Arabic or Hebrew run from right to left
    expect(options(page).first.locator("[dir=auto]")).to_have_text("German")
    expect(page.get_by_role("listbox", name="Suggested skills")).to_have_id(teach.get_attribute("aria-controls"))
    expect(status).to_have_text("4 suggestions")

    # The other field has its own, and only the one with the focus shows them
    page.fill(LEARN_INPUT, "g")
    expect(options(page)).to_have_text(
        ["Guitar 2 people teach it", "German", "Gym", "Bass Guitar 1 person teaches it"])
    expect(teach).to_have_attribute("aria-expanded", "false")
    expect(learn).to_have_attribute("aria-expanded", "true")

    # A click adds one, and the field is ready for the next skill
    options(page).filter(has_text="Bass").click()
    expect(page.locator(LEARN_TAGS)).to_have_text(["Bass Guitar \u00d7"])
    expect(learn).to_have_value("")
    expect(learn).to_be_focused()
    expect(learn).to_have_attribute("aria-expanded", "false")
    expect(options(page)).to_have_count(0)
    expect(status).to_have_text("Bass Guitar added")

    # What is in the list already needs no suggestion, in any spelling
    page.fill(LEARN_INPUT, "guitar")
    expect(options(page)).to_have_text(["Guitar 2 people teach it"])
    expect(status).to_have_text("1 suggestion")
    page.fill(TEACH_INPUT, "chess")
    page.wait_for_timeout(400)
    expect(options(page)).to_have_count(0)
    expect(status).to_have_text("")


def test_the_keyboard_goes_through_the_suggestions(open_page, alice, skills_of_others):
    page = open_profile_setup(open_page, alice)
    # Too low for the whole list
    page.set_viewport_size({"width": 1280, "height": 200})
    page.type(LEARN_INPUT, "g")
    expect(options(page)).to_have_count(4)
    expect_active(page, LEARN_INPUT, None)
    for key, name in [("ArrowDown", "Guitar"), ("ArrowDown", "German"), ("ArrowUp", "Guitar"),
                      ("ArrowUp", "Bass Guitar"), ("ArrowDown", "Guitar"), ("ArrowUp", "Bass Guitar"),
                      ("ArrowUp", "Gym")]:
        page.press(LEARN_INPUT, key)
        expect_active(page, LEARN_INPUT, name)
    page.press(LEARN_INPUT, "Enter")
    expect(page.locator(LEARN_TAGS)).to_have_text(["Gym \u00d7"])
    expect(page.locator(LEARN_INPUT)).to_have_value("")
    expect(page.locator(LEARN_INPUT)).to_be_focused()
    expect(options(page)).to_have_count(0)

    # Up goes to the last one. The other arrow keys, Home, End and more letters
    # go back to the text.
    page.type(LEARN_INPUT, "g")
    expect(options(page)).to_have_count(3)
    for key in ("ArrowLeft", "ArrowRight", "Home", "End"):
        page.press(LEARN_INPUT, "ArrowUp")
        expect_active(page, LEARN_INPUT, "Bass Guitar")
        page.press(LEARN_INPUT, key)
        expect_active(page, LEARN_INPUT, None)
    page.press(LEARN_INPUT, "ArrowDown")
    page.type(LEARN_INPUT, "u")
    expect_active(page, LEARN_INPUT, None)
    expect(options(page)).to_have_count(2)

    # Escape closes the list and keeps the text, and Down opens it again
    page.press(LEARN_INPUT, "Escape")
    expect(options(page)).to_have_count(0)
    expect(page.locator(LEARN_INPUT)).to_have_value("gu")
    page.press(LEARN_INPUT, "ArrowDown")
    expect(options(page)).to_have_count(2)
    expect_active(page, LEARN_INPUT, None)

    # Enter adds what has been typed unless the user went to a suggestion
    page.press(LEARN_INPUT, "Enter")
    expect(page.locator(LEARN_TAGS)).to_have_text(["Gym \u00d7", "gu \u00d7"])
    expect(options(page)).to_have_count(0)


def test_keys_that_mean_something_else_leave_the_suggestions_alone(open_page, alice, skills_of_others):
    page = open_profile_setup(open_page, alice)
    page.type(LEARN_INPUT, "g")
    expect(options(page)).to_have_count(4)
    # Shift selects text, and an input method uses the arrow keys and Enter itself
    for key in ("Shift+ArrowDown", "Shift+ArrowUp", "Control+ArrowDown", "Alt+ArrowDown"):
        page.press(LEARN_INPUT, key)
        expect_active(page, LEARN_INPUT, None)
    for details in ({"key": "ArrowDown", "isComposing": True}, {"key": "ArrowDown", "keyCode": 229}):
        page.dispatch_event(LEARN_INPUT, "keydown", details)
        expect_active(page, LEARN_INPUT, None)
    page.press(LEARN_INPUT, "ArrowDown")
    page.dispatch_event(LEARN_INPUT, "keydown", {"key": "Enter", "isComposing": True})
    expect_active(page, LEARN_INPUT, "Guitar")
    expect(page.locator(LEARN_TAGS)).to_have_count(0)


def test_the_server_is_asked_once_the_typing_pauses(open_page, alice, skills_of_others):
    page = open_profile_setup(open_page, alice, before_load=stop_clock)
    held = hold(page, "GET", SKILLS_API)
    failed = []
    page.on("requestfailed", lambda request: failed.append(request.url))
    for letter in " gui":
        page.press(TEACH_INPUT, letter)
        page.clock.run_for(199)
    page.wait_for_timeout(100)
    assert held == []
    page.clock.run_for(1)
    wait_for(page, held)
    assert held[0].request.url.endswith(f"{SKILLS_API}?search=gui&kind=teach")

    # More letters call that request off, and an empty field or one with only
    # spaces asks for nothing
    page.press(TEACH_INPUT, "t")
    expect(page.locator(TEACH_INPUT)).to_have_value(" guit")
    page.clock.run_for(200)
    wait_for(page, held, 2)
    assert failed == [held[0].request.url]
    held[1].fallback()
    expect(options(page)).to_have_text(["Guitar", "Bass Guitar"])
    for text in ("  ", ""):
        page.fill(TEACH_INPUT, text)
        expect(options(page)).to_have_count(0)
        page.press(TEACH_INPUT, "ArrowDown")
        page.clock.run_for(1000)
    page.wait_for_timeout(100)
    assert len(held) == 2


@pytest.mark.parametrize("how", ["keyboard", "mouse"])
def test_the_list_does_not_change_while_the_user_picks_from_it(open_page, alice, skills_of_others, how):
    page = open_profile_setup(open_page, alice)
    page.type(LEARN_INPUT, "g")
    expect(options(page)).to_have_count(4)
    held = hold(page, "GET", SKILLS_API)
    page.type(LEARN_INPUT, "y")
    wait_for(page, held)
    # The list still has the skills for "g". Those for "gy" are on their way.
    if how == "keyboard":
        page.press(LEARN_INPUT, "ArrowDown")
    else:
        options(page).first.hover()
        page.mouse.down()
    held[0].fallback()
    page.wait_for_timeout(300)
    expect(options(page)).to_have_count(4)
    if how == "keyboard":
        page.press(LEARN_INPUT, "Enter")
    else:
        page.mouse.up()
    expect(page.locator(LEARN_TAGS)).to_have_text(["Guitar \u00d7"])


@pytest.mark.parametrize("pointer, pause, held, step", [
    ("mouse", 100, 0, 0), ("mouse", 600, 600, 0), ("finger", 100, 0, 0), ("finger", 400, 0, 0), ("finger", 100, 0, 40),
], ids=["fast clicks", "slow clicks", "fast taps", "slow taps", "taps side by side"])
def test_a_double_click_on_a_suggestion_presses_nothing_under_the_list(open_page, alice, skills_of_others, pointer,
                                                                       pause, held, step):
    # With a skill in the list already, another one does not move the button
    save_profile(alice.id, "", teach_skills=[], learn_skills=["Go"])
    page = open_profile_setup(open_page, alice, has_touch=True)
    button = page.locator("#save-btn").bounding_box()
    x, y = button["x"] + button["width"] / 2, button["y"] + button["height"] / 2
    page.type(LEARN_INPUT, "g")
    expect(options(page)).to_have_count(4)
    assert page.evaluate("place => document.elementFromPoint(...place).closest('[role=option]') !== null", [x, y])
    # The third one too
    page.mouse.move(x, y)
    for count in (1, 2, 3):
        if pointer == "mouse":
            page.mouse.down(click_count=count)
            page.wait_for_timeout(held)
            page.mouse.up(click_count=count)
        else:
            page.touchscreen.tap(x + (count - 1) * step, y)
        page.wait_for_timeout(pause)
    expect(page.locator(LEARN_TAGS)).to_have_count(2)
    expect(page.locator(LEARN_INPUT)).to_be_focused()
    page.wait_for_timeout(600)
    expect(page.locator("#save-btn")).to_have_text("Save and Start Swiping")
    assert len(saved_profile(alice)[2]) == 1

    # The button works after that
    page.mouse.click(x, y)
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert len(saved_profile(alice)[2]) == 2


@pytest.mark.parametrize("picked_with, saved_with", [("mouse", "mouse"), ("mouse", "key"), ("key", "key")])
def test_a_suggestion_can_be_saved_right_after_a_pick(open_page, alice, skills_of_others, picked_with, saved_with):
    page = open_profile_setup(open_page, alice)
    page.fill("#bio", "Hello")
    page.type(TEACH_INPUT, "gu")
    expect(options(page)).to_have_count(2)
    place = options(page).first.bounding_box()
    if picked_with == "mouse":
        options(page).first.click(position={"x": 5, "y": 5})
    else:
        page.press(TEACH_INPUT, "ArrowDown")
        page.press(TEACH_INPUT, "Enter")
    if saved_with == "mouse":
        # A double click somewhere else selects a word as always
        page.dblclick("#bio", position={"x": 30, "y": 20})
        assert page.evaluate("getSelection().toString()") == "Hello"
        page.click("#save-btn")
    elif picked_with == "mouse":
        # The click of a key can have any place
        page.dispatch_event("#save-btn", "click", {"detail": 0, "clientX": place["x"] + 5, "clientY": place["y"] + 5})
    else:
        page.press("#save-btn", "Enter")
    expect(page).to_have_url(re.compile(r"/swipe$"))
    assert saved_profile(alice) == ("Hello", ["Chess", "Guitar"], [])


def test_escape_calls_off_suggestions_that_are_on_their_way(open_page, alice, skills_of_others):
    page = open_profile_setup(open_page, alice)
    held = hold(page, "GET", SKILLS_API)
    page.type(LEARN_INPUT, "g")
    wait_for(page, held)
    page.press(LEARN_INPUT, "Escape")
    held[0].fallback()
    page.wait_for_timeout(300)
    expect(options(page)).to_have_count(0)

    # Down asks for them again, once however long the key is held down
    for _ in range(5):
        page.keyboard.down("ArrowDown")
    wait_for(page, held, 2)
    page.wait_for_timeout(300)
    assert len(held) == 2
    held[1].fallback()
    expect(options(page)).to_have_count(4)


def test_the_browser_keeps_its_own_list_off_when_the_user_comes_back(open_page, alice):
    # It gets to keep the text of the fields only while the page goes away
    page = open_profile_setup(open_page, alice)
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }))")
    for field in (TEACH_INPUT, LEARN_INPUT):
        expect(page.locator(field)).not_to_have_attribute("autocomplete", "off")
    come_back(page)
    for field in (TEACH_INPUT, LEARN_INPUT):
        expect(page.locator(field)).to_have_attribute("autocomplete", "off")


def test_leaving_the_field_closes_the_suggestions(open_page, alice, skills_of_others):
    page = open_profile_setup(open_page, alice)
    page.type(LEARN_INPUT, "g")
    expect(options(page)).to_have_count(4)
    page.focus("#bio")
    expect(options(page)).to_have_count(0)
    expect(page.locator("[role=status]")).to_have_text("")

    # Suggestions that come after that are not shown either
    held = hold(page, "GET", SKILLS_API)
    page.fill(LEARN_INPUT, "gu")
    wait_for(page, held)
    page.focus("#bio")
    held[0].fallback()
    page.wait_for_timeout(300)
    expect(options(page)).to_have_count(0)


def test_enter_adds_what_is_typed_after_a_suggestion_was_active(open_page, alice, skills_of_others):
    page = open_profile_setup(open_page, alice)
    page.type(LEARN_INPUT, "g")
    expect(options(page)).to_have_count(4)
    page.press(LEARN_INPUT, "ArrowDown")
    expect_active(page, LEARN_INPUT, "Guitar")
    # The suggestions for the new text are still on their way
    held = hold(page, "GET", SKILLS_API)
    page.type(LEARN_INPUT, "o")
    wait_for(page, held)
    expect_active(page, LEARN_INPUT, None)
    page.press(LEARN_INPUT, "Enter")
    expect(page.locator(LEARN_TAGS)).to_have_text(["go \u00d7"])


@pytest.mark.parametrize("response", [
    {"status": 500, "content_type": "text/plain", "body": "Internal Server Error"},
    {"status": 404, "json": {"detail": "Not Found"}},
    None,
], ids=["server error", "older server", "no connection"])
def test_a_skill_field_works_without_suggestions(open_page, alice, skills_of_others, response):
    page = open_profile_setup(open_page, alice)
    page.type(LEARN_INPUT, "g")
    expect(options(page)).to_have_count(4)
    messages = []
    page.on("console", lambda message: messages.append(message.text) if "API Error" in message.text else None)
    page.route(lambda url: urlparse(url).path == SKILLS_API,
               lambda route: route.fulfill(**response) if response else route.abort())
    page.type(LEARN_INPUT, "u")
    # The skills for "g" would not fit any more
    expect(options(page)).to_have_count(0)
    page.press(LEARN_INPUT, "Enter")
    expect(page.locator(LEARN_TAGS)).to_have_text(["gu \u00d7"])
    assert error_alerts(page) == messages == []


def test_suggestions_without_a_session_do_not_lead_to_the_login_page(open_page, alice, skills_of_others):
    # The page would lose what has been typed. Saving it leads there.
    page = open_profile_setup(open_page, alice)
    loads = []
    page.on("framenavigated", lambda frame: loads.append(urlparse(frame.url).path))
    page.evaluate("localStorage.removeItem('skillswap-test-token')")
    page.type(LEARN_INPUT, "g")
    page.wait_for_timeout(500)
    assert loads == []
    page.click("#save-btn")
    expect(page).to_have_url(re.compile(r"/login$"))


def test_six_suggestions_are_shown_without_the_skills_in_the_list(open_page, alice, bob):
    names = [f"Skill {number}" for number in range(10)]
    save_profile(bob.id, "", teach_skills=names, learn_skills=[])
    save_profile(alice.id, "", teach_skills=[], learn_skills=["SKILL 0", "skill  2"])
    page = open_profile_setup(open_page, alice)
    page.type(LEARN_INPUT, "skill")
    expect(options(page)).to_have_text([f"Skill {number} 1 person teaches it" for number in (1, 3, 4, 5, 6, 7)])


def test_a_suggestion_waits_in_the_field_until_the_profile_has_loaded(open_page, alice, skills_of_others):
    requests = []
    page = open_page(alice, "/profile-setup",
                     before_load=lambda page: requests.append(hold(page, "GET", "/api/profile")))
    held, = requests
    wait_for(page, held)
    page.type(TEACH_INPUT, "chess")
    # Nobody knows yet that it is in the list already
    options(page).click()
    expect(page.locator(TEACH_INPUT)).to_have_value("chess")
    expect(options(page)).to_have_count(0)
    held[0].fallback()
    expect(page.locator(TEACH_TAGS)).to_have_text(["Chess \u00d7"])
    page.press(TEACH_INPUT, "Enter")
    expect(page.locator("[role=status]")).to_have_text("Chess is already in this list")
    expect(page.locator(TEACH_TAGS)).to_have_count(1)


LOAD_NOTICE = ".load-notice"
# The pages that show the user's own data, with the request that gets it, what
# they show once it is there, and the start of the message when it cannot be loaded
OWN_PAGES = {
    "/profile": ("/api/profile", "#username", "Your profile could not be loaded."),
    "/profile-setup": ("/api/profile", "#bio", "Your profile could not be loaded."),
    "/matches": ("/api/matches", ".match-item", "Your matches could not be loaded."),
}
# The swipe page too, which has its message on the card
LOADING_PAGES = {**OWN_PAGES, "/swipe": ("/api/swipe", "#btn-like:enabled", "Could not load a profile")}


def expect_not_loaded(page, path, reason):
    """Expects the page to say that it could not load what it shows, and why."""
    problem = LOADING_PAGES[path][2]
    if path == "/swipe":
        expect(page.locator("#profile-name")).to_have_text(problem)
        expect(page.locator(".alert-error")).to_have_text(reason)
    else:
        expect(page.locator(f"{LOAD_NOTICE} [role=alert]")).to_have_text(f"{problem} {reason}")


@pytest.mark.parametrize("path", OWN_PAGES)
def test_a_page_that_cannot_load_says_why_and_tries_again(fake, open_page, alice, bob, path):
    # These pages once stayed on "Loading..." for good
    endpoint, content, problem = OWN_PAGES[path]
    save_profile(alice.id, "Hi", teach_skills=["Python"], learn_skills=[])
    matched(fake, alice, bob)
    requests = []
    page = open_page(alice, path, before_load=lambda page: requests.append(hold(page, "GET", endpoint)))
    held = requests[0]
    wait_for(page, held)
    held[0].fulfill(status=500, content_type="text/plain", body="Internal Server Error")
    alert = page.locator(f"{LOAD_NOTICE} [role=alert]")
    expect(alert).to_have_text(f"{problem} Something went wrong (error 500)")
    expect(page.locator(content)).to_be_hidden()
    expect(page.get_by_text("Loading...")).to_be_hidden()
    if path == "/matches":
        expect(page.locator("#search-matches")).to_be_hidden()

    # A second click while it tries again does nothing
    retry = page.locator(f"{LOAD_NOTICE} button")
    expect(retry).to_have_text("Try again")
    retry.dblclick()
    wait_for(page, held, 2)
    expect(retry).to_have_text("Loading...")
    held[1].abort()
    expect(alert).to_have_text(f"{problem} Check your connection and try again.")
    expect(retry).to_have_text("Try again")
    expect(retry).to_be_focused()
    assert len(held) == 2

    page.keyboard.press("Enter")
    wait_for(page, held, 3)
    held[2].fallback()
    expect(page.locator(LOAD_NOTICE)).to_have_count(0)
    expect(page.locator(content)).to_be_visible()
    # The focus is on what the notice made room for, so Tab goes on from there
    assert page.evaluate("document.activeElement !== document.body")
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.closest('.page-container') !== null")
    if path == "/matches":
        expect(page.locator("#match-count")).to_have_text("(1)")
        expect(page.locator("#search-matches")).to_be_visible()


@pytest.mark.parametrize("path", LOADING_PAGES)
def test_a_page_that_gets_no_answer_in_time_can_try_again(fake, open_page, alice, bob, path):
    endpoint, content, _ = LOADING_PAGES[path]
    if path == "/matches":
        matched(fake, alice, bob)
    requests = []

    def prepare(page):
        stop_clock(page)
        requests.append(hold(page, "GET", endpoint))

    page = open_page(alice, path, before_load=prepare)
    held = requests[0]
    retry = page.get_by_role("button", name="Try again")
    for count in (1, 2):
        wait_for(page, held, count)
        page.clock.run_for(14999)
        expect(retry).to_have_count(0)
        with page.expect_console_message(lambda message: "API Error [GET" in message.text):
            page.clock.run_for(1)
        expect_not_loaded(page, path, "Check your connection and try again.")
        retry.click()
    wait_for(page, held, 3)
    held[2].fallback()
    expect(page.locator(content)).to_be_visible()
    expect(retry).to_have_count(0)


def test_the_swipe_page_can_try_again_after_a_failure(fake, open_page, alice, bob, carol):
    page = open_page(alice, "/swipe")
    other = {bob.username: carol.username, carol.username: bob.username}
    name = page.locator("#profile-name")
    expect(name).to_have_text(re.compile("bob|carol"))
    shown = name.inner_text()
    fail_swipe_requests(page, "GET")
    page.focus("#btn-pass")
    page.keyboard.press("Enter")
    expect(name).to_have_text("Could not load a profile")
    # Pass and Like are turned off now, so the focus cannot stay there
    retry = page.get_by_role("button", name="Try again")
    expect(retry).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(".alert-error")).to_have_text("Something went wrong (error 500)")
    expect(retry).to_be_focused()
    expect(page.locator("#btn-like")).to_be_disabled()

    page.unroute("**/api/swipe")
    page.keyboard.press("Enter")
    expect(name).to_have_text(other[shown])
    expect(retry).to_have_count(0)
    expect(page.locator("#swipe-card")).to_be_focused()
    page.click("#btn-like")
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")


def test_a_failure_behind_the_match_popup_does_not_take_the_focus(fake, open_page, alice, bob):
    like(fake, bob, alice)
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")
    fail_swipe_requests(page, "GET")
    page.focus("#btn-like")
    page.keyboard.press("Enter")
    expect(page.locator("#match-overlay")).to_be_visible()
    retry = page.get_by_role("button", name="Try again")
    expect(retry).to_be_visible()
    expect(retry).not_to_be_focused()

    page.click("#btn-keep-swiping")
    expect(page.locator("#match-overlay")).to_be_hidden()
    page.unroute("**/api/swipe")
    retry.click()
    expect(page.locator("#swipe-card")).to_contain_text("No more profiles for now")


@pytest.mark.parametrize("path", [*LOADING_PAGES, "/chat?username=bob"])
def test_a_signed_out_visitor_goes_to_the_login_and_nothing_else_happens(open_page, bob, path):
    requests, held = [], []

    def stay(page):
        # A 204 answer keeps the page in place when it sends the browser to the login page
        page.route("**/login", lambda route: (requests.append("login"), route.fulfill(status=204)))
        page.on("request", lambda request: requests.append(urlparse(request.url).path)
                if "/api/" in request.url else None)
        # Chromium does not finish loading a page that stays like this, so its
        # scripts, which need /config, wait until it has loaded
        held.append(hold(page, "GET", "/config"))

    page = open_page(None, path, before_load=stay)
    config = held[0]
    wait_for(page, config)
    config[0].fallback()
    wait_for(page, requests)
    page.wait_for_timeout(300)
    assert requests == ["login"]
    expect(page.locator(LOAD_NOTICE)).to_have_count(0)
    assert page.evaluate("window.shownAlerts") == []


def test_back_on_the_login_page_does_not_lead_to_it_again(open_page):
    page = open_page(None, "/")
    page.goto("/profile")
    expect(page).to_have_url(re.compile(r"/login$"))
    page.go_back()
    # Long enough for a page that needs a login to send the browser there again
    page.wait_for_timeout(500)
    assert urlparse(page.url).path == "/"


def stop_renewals(page, how):
    """Makes supabase-js fail to renew an expired session until the page is opened again.

    When Supabase Auth cannot be reached, supabase-js says so ("refused") and
    keeps the session for a later try. When there is no answer, it waits. A
    "late answer" renews the session after 10 seconds.
    Returns a list that gets an entry each time the page waits.
    """
    waits = []
    page.on("console", lambda message: waits.append(message) if message.text == "Waiting for the session" else None)
    page.add_init_script("""if (!sessionStorage.getItem("opened")) {
        sessionStorage.setItem("opened", "yes");
        %s
    }""" % {
        "refused": """window.supabaseStubSessionError = {
            name: "AuthRetryableFetchError", message: "Failed to fetch", status: 0 };""",
        "no answer": """window.supabaseStubSessionWait = {
            then() { console.log("Waiting for the session"); } };""",
        "late answer": """window.supabaseStubSessionWait = {
            then(resolve) {
                console.log("Waiting for the session");
                setTimeout(() => { window.supabaseStubSessionWait = null; resolve(); }, 10000);
            } };""",
    }[how])
    return waits


@pytest.mark.parametrize("how", ["refused", "no answer"])
@pytest.mark.parametrize("path", LOADING_PAGES)
def test_a_page_stays_when_the_session_cannot_be_renewed_for_now(fake, open_page, alice, bob, path, how):
    _, content, _ = LOADING_PAGES[path]
    if path == "/matches":
        matched(fake, alice, bob)
    renewals = []

    def prepare(page):
        stop_clock(page)
        renewals.append(stop_renewals(page, how))

    page = open_page(alice, path, before_load=prepare)
    retry = page.get_by_role("button", name="Try again")
    if how == "no answer":
        wait_for(page, renewals[0])
        page.clock.run_for(14999)
        expect(retry).to_have_count(0)
        page.clock.run_for(1)
    expect_not_loaded(page, path, "Check your connection and try again.")
    # supabase-js does not ask Supabase Auth again before a minute has passed,
    # so the button opens the page again. A 204 answer keeps this one in place.
    opened = []
    page.route(lambda url: urlparse(url).path == path,
               lambda route: (opened.append(route), route.fulfill(status=204)), times=1)
    retry.click()
    wait_for(page, opened)
    page.wait_for_timeout(100)
    expect(page.locator("#profile-name" if path == "/swipe" else f"{LOAD_NOTICE} button")).to_have_text("Loading...")
    page.reload()
    expect(page.locator(content)).to_be_visible()
    expect(retry).to_have_count(0)
    assert urlparse(page.url).path == path


def test_the_login_check_and_the_request_share_the_time_limit(open_page, alice):
    renewals, requests = [], []

    def prepare(page):
        stop_clock(page)
        renewals.append(stop_renewals(page, "late answer"))
        requests.append(hold(page, "GET", "/api/profile"))

    page = open_page(alice, "/profile", before_load=prepare)
    held = requests[0]
    wait_for(page, renewals[0])
    page.clock.run_for(10000)
    wait_for(page, held)
    page.clock.run_for(4999)
    expect(page.locator(LOAD_NOTICE)).to_have_count(0)
    with page.expect_console_message(lambda message: "API Error [GET /profile]" in message.text):
        page.clock.run_for(1)
    expect_not_loaded(page, "/profile", "Check your connection and try again.")


def test_try_again_keeps_the_page_while_offline(open_page, alice):
    # Without a connection, opening the page again would leave the browser's own error page
    page = open_page(alice, "/profile", before_load=lambda page: stop_renewals(page, "refused"))
    alert = page.locator(f"{LOAD_NOTICE} [role=alert]")
    expect_not_loaded(page, "/profile", "Check your connection and try again.")
    first = alert.element_handle()
    page.context.set_offline(True)
    page.get_by_role("button", name="Try again").click()
    # The message comes again, for screen readers too
    page.wait_for_function("(alert) => !alert.isConnected", arg=first)
    expect_not_loaded(page, "/profile", "Check your connection and try again.")

    page.context.set_offline(False)
    page.get_by_role("button", name="Try again").click()
    expect(page.locator("#username")).to_have_text("alice")


@pytest.mark.parametrize("how", ["refused", "no answer"])
def test_the_chat_opens_while_the_session_cannot_be_renewed(fake, open_page, alice, bob, how):
    matched(fake, alice, bob)
    message(fake, bob, alice, "Hello?")
    renewals = []
    page = open_chat(open_page, alice, "bob", before_load=lambda page: renewals.append(stop_renewals(page, how)))
    if how == "no answer":
        wait_for(page, renewals[0])
        page.clock.run_for(14999)
        expect(page.locator(STATUS)).to_have_count(0)
        page.clock.run_for(1)
    expect(page.locator(STATUS)).to_have_text("Messages could not be loaded. Trying again in 6 seconds.")
    if how == "refused":
        # supabase-js renews the session at a later try
        page.evaluate("window.supabaseStubSessionError = null")
        page.clock.run_for(6000)
    else:
        # supabase-js never stops waiting, so only a new page helps
        page.reload()
    expect(page.locator(MESSAGE_TEXTS)).to_have_text(["Hello?"])
    expect(page.locator(STATUS)).to_have_text("")


# Long words, such as links, break inside their boxes rather than widening the page
LONG_WORD = "https://example.com/" + "a" * 280
PHONE_AND_DESKTOP = [{"width": 390, "height": 844}, {"width": 1280, "height": 800}]


def overflowing(page, *selectors):
    """What on the page is wider than the window, or than its own box"""
    page.evaluate("() => Promise.all(document.getAnimations().map((animation) => animation.finished))")
    return page.evaluate("""(selectors) => {
        const found = [];
        const width = document.documentElement.clientWidth;
        if (document.documentElement.scrollWidth > width) {
            found.push(`the page is ${document.documentElement.scrollWidth}px wide`);
        }
        for (const selector of selectors) {
            const elements = document.querySelectorAll(selector);
            if (elements.length === 0) found.push(`no ${selector}`);
            for (const element of elements) {
                const box = element.getBoundingClientRect();
                if (element.scrollWidth > element.clientWidth + 1 || box.left < -1 || box.right > width + 1) {
                    found.push(`${selector}: ${Math.round(box.left)} to ${Math.round(box.right)}px`);
                }
            }
        }
        return found;
    }""", selectors)


@pytest.mark.parametrize("size", PHONE_AND_DESKTOP)
def test_long_words_wrap_on_profiles_and_cards(fake, open_page, alice, size):
    name = "y" * 60
    other = fake.add_user("z" * 60 + "@example.com", name)
    skill = "s" * main.MAX_SKILL_LENGTH
    save_profile(other.id, f"My site: {LONG_WORD}", teach_skills=[skill, "Go"], learn_skills=["Guitar"])
    save_profile(alice.id, "Hi", teach_skills=["Guitar"], learn_skills=[skill])
    like(fake, other, alice)
    save_profile(fake.add_user("bob@example.com").id, "", teach_skills=[skill], learn_skills=[])

    for path, ready, selectors in [
            ("/profile", "#bio", ["#username", "#email", "#bio", ".skill-tag"]),
            ("/profile-setup", "#teach-skills-container .skill-tag", [".skill-tag"])]:
        page = open_page(other, path)
        page.set_viewport_size(size)
        expect(page.locator(ready).first).not_to_be_empty()
        assert overflowing(page, *selectors) == [], path

    page.type(LEARN_INPUT, "sss")
    expect(options(page)).to_have_text(f"{skill} 1 person teaches it")
    assert overflowing(page, ".skill-suggestions", ".skill-suggestion", ".skill-suggestion > *") == []

    page = open_page(alice, "/swipe")
    page.set_viewport_size(size)
    expect(page.locator("#profile-name")).to_have_text(name)
    expect(page.locator("#profile-fit")).to_have_text(f"Can teach you {skill}, and wants to learn Guitar from you")
    assert overflowing(page, "#profile-name", "#profile-bio", "#profile-fit", ".skill-tag") == []
    page.click("#btn-like")
    expect(page.locator("#match-desc")).to_have_text(f"You and {name} can now message each other")
    assert overflowing(page, "#match-desc") == []


@pytest.mark.parametrize("size", PHONE_AND_DESKTOP)
def test_long_words_wrap_in_the_chat(fake, open_page, alice, size):
    name = "y" * 60
    other = fake.add_user("other@example.com", name)
    matched(fake, alice, other)
    message(fake, other, alice, LONG_WORD)
    message(fake, alice, other, f"Mine is {LONG_WORD}")
    page = open_chat(open_page, alice, name)
    page.set_viewport_size(size)
    expect(page.locator(MESSAGE_TEXTS)).to_have_text([LONG_WORD, f"Mine is {LONG_WORD}"])
    assert overflowing(page, BUBBLES) == []

    unmatch_button(page, name).click()
    confirm_unmatch(page, name)
    expect(page.locator(STATUS)).to_have_text(f"You unmatched {name}.")
    assert overflowing(page, STATUS) == []


@pytest.mark.parametrize("size", PHONE_AND_DESKTOP)
def test_long_words_wrap_in_notices(fake, open_page, alice, size):
    name = "y" * 60
    matched(fake, alice, fake.add_user("other@example.com", name))
    # With the page's clock stopped, the toast stays until it is measured
    page = open_page(alice, "/matches", before_load=lambda page: page.clock.pause_at(CLOCK_START))
    page.set_viewport_size(size)
    unmatch_button(page, name).click()
    confirm_unmatch(page, name)
    expect(page.locator(".alert-success")).to_have_text(f"You unmatched {name}.")
    assert overflowing(page, ".alert-toast") == []

    page = open_form(open_page, "/signup")
    page.set_viewport_size(size)
    page.evaluate("window.supabaseStubSignUp = {}")
    email = "z" * 60 + "@example.com"
    fill_signup(page, "Newcomer", email=email)
    page.click(SIGNUP_BUTTON)
    expect(page.locator("#signup-confirm")).to_contain_text(email)
    assert overflowing(page, ".form-notice") == []


@pytest.mark.parametrize("size", PHONE_AND_DESKTOP)
def test_a_long_last_message_stays_on_one_line(fake, open_page, alice, bob, size):
    name = "x" * 80
    other = fake.add_user("long@example.com", name)
    matched(fake, alice, bob)
    matched(fake, alice, other)
    message(fake, bob, alice, "Hi")
    message(fake, alice, other, f"Mine is {LONG_WORD}")
    page = open_page(alice, "/matches")
    page.set_viewport_size(size)
    lines = page.locator(LAST_MESSAGES)
    expect(lines).to_have_text([f"You: Mine is {LONG_WORD[:92]}\u2026", "Hi"])
    page.evaluate("() => Promise.all(document.getAnimations().map((animation) => animation.finished))")
    # The long one is cut off at the edge of its row, and is no taller than the short one
    long_line, short_line = lines.first, lines.last
    text = long_line.locator("[dir=auto]")
    assert text.evaluate("el => el.scrollWidth > el.clientWidth")
    assert text.evaluate("el => getComputedStyle(el).textOverflow") == "ellipsis"
    assert text.bounding_box()["x"] + text.bounding_box()["width"] <= (
        long_line.bounding_box()["x"] + long_line.bounding_box()["width"] + 0.5)
    assert long_line.bounding_box()["height"] == short_line.bounding_box()["height"]
    assert long_line.bounding_box()["x"] + long_line.bounding_box()["width"] <= (
        unmatch_button(page, name).bounding_box()["x"])
    assert page.evaluate("document.documentElement.scrollWidth") <= size["width"]
    box = unmatch_button(page, name).bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"]
