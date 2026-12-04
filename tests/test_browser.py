"""End-to-end tests of the pages in Chromium, against the real app and the in-memory Supabase.

The app runs in a background thread. The browser loads supabase_stub.js in
place of supabase-js from the CDN and may not reach any other outside address.
Install the browser once with: python -m playwright install chromium
"""
import os
import re
import socket
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import pytest
import uvicorn
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright

import main
from backend.database import save_profile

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
def server(fake):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    app_server = uvicorn.Server(uvicorn.Config(main.app, log_level="warning"))
    thread = threading.Thread(target=app_server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not app_server.started:
        assert time.monotonic() < deadline, "the app did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    app_server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def open_page(browser, server):
    """Returns a function that opens a page, signed in as the given user or signed out.

    before_load, if given, gets the page before it loads, to add routes. Any
    uncaught error in a page fails the test.
    """
    contexts = []
    page_errors = []

    def open_as(user, path, before_load=None):
        context = browser.new_context(base_url=server)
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


def test_a_double_click_saves_one_swipe(fake, open_page, alice, bob, carol):
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")
    page.dblclick("#btn-like")
    expect(page.locator("#profile-name")).to_have_text("carol")
    page.wait_for_timeout(1000)
    assert [row["swiped_id"] for row in fake.rows("swipes", swiper_id=alice.id)] == [bob.id]
    assert error_alerts(page) == []
    expect(page.locator("#profile-name")).to_have_text("carol")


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
        (open_page(alice, f"/chat?username={quote(name)}"), "#message-list .message-received div", f"hello {payload}"),
        (open_page(alice, f"/chat?username={quote(name)}"), "#chat-username", name),
        (open_page(mallory, "/profile"), "#bio", f"bio {payload}"),
    ]
    for page, selector, text in pages:
        expect(page.locator(selector).first).to_have_text(text)
        assert page.locator("img[src=x]").count() == 0
        assert page.evaluate("window.injected") is None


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
])
def test_failed_requests_show_the_server_message(fake, open_page, alice, bob, status, content_type, body, message):
    page = open_page(alice, "/swipe")
    expect(page.locator("#profile-name")).to_have_text("bob")
    page.route("**/api/swipe", lambda route: route.fulfill(status=status, content_type=content_type, body=body)
               if route.request.method == "POST" else route.fallback())
    page.click("#btn-pass")
    expect(page.locator(".alert-error")).to_have_text(message)
