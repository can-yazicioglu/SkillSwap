"""Checks that people can use the pages with a screen reader, with the keyboard alone and with weaker eyesight.

axe-core looks at every page in every state worth a look, and so does a check
of the contrast of each text and field. A program finds only some of the
problems, so the other tests use the pages the way these people do. The
yardstick is level AA of the Web Content Accessibility Guidelines (WCAG) 2.2.
"""
import base64
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import expect

import main
from backend.database import save_profile
from test_browser import (BUBBLES, MATCH_NAMES, error_alerts, fail_swipe_requests, hold, like, matched, message,
                          open_form, open_matches, open_profile_setup, open_swipe_on, report_button, report_dialog,
                          second_click, send_report, stop_clock, wait_for)

CONTRAST = (Path(__file__).resolve().parent / "contrast.js").read_text()
HIDE_TEXTS = "*, ::placeholder { color: transparent !important; transition: none !important; }"
AXE_RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]

PHONE = {"width": 390, "height": 844}
# High enough to have all of each page in view
WHOLE_PAGE = [{"width": 390, "height": 1100}, {"width": 1280, "height": 1100}]
# What is left of a screen of 1280 by 1024 when someone zooms in to 400 percent
ZOOMED_IN = {"width": 320, "height": 256}
# What a browser leaves of the screen of a phone that is held sideways
SIDEWAYS = [{"width": 844, "height": 340}, {"width": 667, "height": 331}, {"width": 640, "height": 280}]

POPUP = "#match-overlay"
NOBODY_LEFT = "No more profiles for now"


@pytest.fixture
def people(fake, alice, bob, carol):
    """Alice has Bob on her swipe card, who likes her already, and matches with Carol and Dave"""
    dave = fake.add_user("dave@example.com", "dave")
    save_profile(alice.id, "I play the guitar.", teach_skills=["Guitar", "Cooking"], learn_skills=["Python"])
    save_profile(bob.id, "I write software.", teach_skills=["Python", "Go"], learn_skills=["Guitar", "Chess"])
    like(fake, bob, alice)
    matched(fake, alice, carol)
    matched(fake, alice, dave)
    message(fake, carol, alice, "Hi Alice")
    message(fake, alice, carol, "Hello Carol, guitar on Friday?")


def settle(page):
    """Waits until nothing moves or fades any more"""
    # A transition that gives way to another one never finishes
    page.evaluate("() => Promise.allSettled(document.getAnimations().map((animation) => animation.finished))")


def axe_problems(page):
    """What axe-core finds wrong with the page: the rule, the element and the reason"""
    answer = Axe().run(page, options={"runOnly": AXE_RULES, "resultTypes": ["violations"]}).response
    return [f"{rule['id']}: {node['html']} {node['failureSummary']}"
            for rule in answer["violations"] for node in rule["nodes"]]


def faint_parts(page, parts=None):
    """What is too faint against its surroundings, out of these parts or else of all texts and fields in view"""
    page.add_script_tag(content=CONTRAST)
    if parts is None:
        parts = page.evaluate("findParts()")
    assert parts
    hidden = page.add_style_tag(content=HIDE_TEXTS)
    picture = base64.b64encode(page.screenshot()).decode()
    hidden.evaluate("(style) => style.remove()")
    return page.evaluate("([picture, parts]) => findFaint(picture, parts)",
                         [f"data:image/png;base64,{picture}", parts])


def visit(path, shows, signed_in=True, answer=None):
    """A state of a page: how it opens, also when its first request to the API gets this answer"""
    def prepare(page):
        if answer is not None:
            page.route("**/api/**", lambda route: route.fulfill(**answer))

    def open_state(open_page, alice):
        page = open_page(alice if signed_in else None, path, before_load=prepare)
        expect(page.locator(shows).first).to_be_visible()
        return page

    return open_state


def after(open_state, act, shows):
    """A state of a page: what it shows after someone did something on it"""
    def open_next(open_page, alice):
        page = open_state(open_page, alice)
        act(page)
        expect(page.locator(shows).first).to_be_visible()
        return page

    return open_next


def form(path):
    return lambda open_page, alice: open_form(open_page, path)


def submit(page, **fields):
    for name, value in fields.items():
        page.fill(f"#{name.replace('_', '-')}", value)
    page.click("button[type=submit]")


def sign_up(page):
    page.evaluate("window.supabaseStubSignUp = {}")
    submit(page, username="newcomer", email="newcomer@example.com", password="secret1", confirm_password="secret1")


def show_toast(kind):
    """Shows a toast that stays, since no timer runs that would take it away"""
    return lambda page: page.evaluate("""(kind) => {
        const { setTimeout } = window;
        window.setTimeout = () => 0;
        showAlert("Something happened", kind);
        window.setTimeout = setTimeout;
    }""", kind)


def suggest(page):
    page.locator("#learn-skill-input").press_sequentially("g")
    page.locator("[role=option]").first.wait_for()
    page.keyboard.press("ArrowDown")


def open_menu(page):
    page.set_viewport_size(PHONE)
    page.get_by_role("button", name="Menu").click()


FAILURE = {"status": 500, "content_type": "text/plain", "body": "Internal Server Error"}
SWIPE = visit("/swipe", ".swipe-fit")
MATCHES = visit("/matches", MATCH_NAMES)
CHAT = visit("/chat?username=carol", BUBBLES)
PROFILE = visit("/profile", ".skill-tag")
STATES = {
    "start page": visit("/", "h1", signed_in=False),
    "unknown page": visit("/no-such-page", "h1", signed_in=False),
    "login": form("/login"),
    "login, fields left empty": after(form("/login"), submit, "#email-error"),
    "signup, fields left empty": after(form("/signup"), submit, "#email-error"),
    "signup, address to confirm": after(form("/signup"), sign_up, "#signup-confirm"),
    "swipe": SWIPE,
    "swipe, match": after(SWIPE, lambda page: page.click("#btn-like"), POPUP),
    "swipe, report without a reason": after(
        SWIPE, lambda page: (report_button(page, "bob").click(), page.click("text=Send report")), ".form-error.show"),
    "swipe, nobody left": visit("/swipe", f"text={NOBODY_LEFT}", answer={"content_type": "application/json", "body": "null"}),
    "swipe, not loaded": visit("/swipe", "text=Try again", answer=FAILURE),
    "matches": MATCHES,
    "matches, menu open": after(MATCHES, open_menu, "#logout-btn"),
    "matches, nothing found": after(MATCHES, lambda page: page.fill("#search-matches", "zz"), "text=No matches found"),
    "matches, unmatch dialog": after(
        MATCHES, lambda page: page.click("text=Unmatch >> nth=0"), "text=Unmatch carol?"),
    "matches, none": visit("/matches", "text=Swipe more", answer={"json": {"usernames": [], "matches": []}}),
    "matches, not loaded": visit("/matches", ".load-notice", answer=FAILURE),
    "chat": CHAT,
    "chat, error toast": after(CHAT, show_toast("error"), ".alert-error"),
    "chat, success toast": after(CHAT, show_toast("success"), ".alert-success"),
    "chat, other toast": after(CHAT, show_toast("info"), ".alert-info"),
    "chat, no messages": visit("/chat?username=dave", "text=Say hello"),
    "chat, closed": visit("/chat?username=bob", ".chat-status-error"),
    "profile": PROFILE,
    "profile, not loaded": visit("/profile", ".load-notice", answer=FAILURE),
    "profile setup": after(visit("/profile-setup", ".skill-tag"), suggest, "[role=option][aria-selected=true]"),
    "profile setup, not loaded": visit("/profile-setup", ".load-notice", answer=FAILURE),
}


@pytest.mark.parametrize("state", STATES)
def test_every_page_passes_the_checks_of_axe_and_is_easy_to_see(people, open_page, alice, state):
    page = STATES[state](open_page, alice)
    for size in WHOLE_PAGE:
        page.set_viewport_size(size)
        settle(page)
        assert page.evaluate("document.documentElement.scrollHeight <= innerHeight")
        assert axe_problems(page) == []
        assert faint_parts(page) == []
        # The heading behind an open dialog counts too
        assert page.locator("h1:visible, [role=heading][aria-level='1']:visible").count() == 1

    page.set_viewport_size(ZOOMED_IN)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "the page scrolls sideways"


def test_the_checks_find_what_they_look_for(open_page):
    page = open_page(None, "/")
    # Two tiny links next to each other, one of them without a name, a colour that
    # stands out on one end of a gradient only, which axe-core cannot tell, a faint
    # text that lets clicks through to what it covers, and fields that only a
    # border or only their fill can set apart from the page
    page.set_content("""<!DOCTYPE html><html lang="en"><title>A page with problems</title>
        <style>
          a { float: left; width: 10px; height: 10px; } p { color: #CED2E6; }
          input { height: 50px; margin: 10px; border: 0 solid black; background: #F0F0F5; }
        </style>
        <main style="min-height: 100vh; background: linear-gradient(90deg, #3375C0, #7B2FBE);">
          <h1 style="color: white;">Problems</h1>
          <p>Hard to read</p><p style="text-align: right;">Easy to read</p>
          <a href="/here" aria-label="Here"></a><a href="/there"></a>
          <input id="on-the-gradient" aria-label="On the gradient">
          <div style="background: white;">
            <input id="without-border" aria-label="Without a border">
            <input id="with-border" aria-label="With a border" style="border-width: 1px;">
          </div>
        </main>
        <div role="status" style="position: fixed; bottom: 0; background: white; color: #888; pointer-events: none;">
          A faint toast</div>""")
    assert sorted(problem.split(":")[0] for problem in axe_problems(page)) == [
        "color-contrast", "link-name", "target-size", "target-size"]
    assert faint_parts(page) == ["Hard to read (3.1 instead of 4.5)", "A faint toast (3.5 instead of 4.5)",
                                 "the field without-border (1.1 instead of 3)"]


WITH_MENU = {
    "/swipe": ("Swipe", ".swipe-fit"),
    "/matches": ("Matches", MATCH_NAMES),
    "/profile": ("Profile", ".skill-tag"),
    "/profile-setup": (None, ".skill-tag"),
    "/chat?username=carol": (None, BUBBLES),
}


@pytest.mark.parametrize("path", WITH_MENU)
def test_the_first_tab_stop_skips_the_menu(people, open_page, alice, path):
    page = open_page(alice, path, viewport=ZOOMED_IN)
    expect(page.locator(WITH_MENU[path][1]).first).to_be_visible()
    skip_link = page.get_by_role("link", name="Skip to content")
    expect(skip_link).not_to_be_in_viewport()
    page.keyboard.press("Tab")
    expect(skip_link).to_be_focused()
    expect(skip_link).to_be_in_viewport(ratio=1)

    page.keyboard.press("Enter")
    content = page.get_by_role("main")
    expect(content).to_be_focused()
    expect(skip_link).not_to_be_in_viewport()
    # The menu stays in view while the page scrolls, and must not cover the start of the content
    menu = page.get_by_role("navigation").bounding_box()
    assert content.bounding_box()["y"] >= menu["y"] + menu["height"]
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.closest('main') !== null")
    # A click on the page moves the focus nowhere, as before
    expect(content).not_to_have_attribute("tabindex", "-1")


@pytest.mark.parametrize("path", WITH_MENU)
def test_the_menu_marks_the_page_that_is_open(people, open_page, alice, path):
    page = open_page(alice, path)
    name, shows = WITH_MENU[path]
    expect(page.locator(shows).first).to_be_visible()
    marked = page.locator("nav [aria-current=page]")
    expect(marked).to_have_text([name] if name else [])
    # Not by colour alone, which not everyone sees
    underlined = page.locator("nav a").evaluate_all(
        "(links) => links.filter((link) => getComputedStyle(link).textDecorationLine === 'underline')"
        ".map((link) => link.textContent)")
    assert underlined == ([name] if name else [])


def test_the_menu_of_a_phone_works_with_the_keyboard(people, open_page, alice):
    page = open_page(alice, "/matches", viewport=PHONE)
    expect(page.locator(MATCH_NAMES).first).to_be_visible()
    button = page.get_by_role("button", name="Menu")
    links = page.get_by_role("navigation").get_by_role("link", name=re.compile("^(Swipe|Matches|Profile)$"))
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(links).to_have_count(0)

    button.focus()
    page.keyboard.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(links).to_have_count(3)
    page.keyboard.press("Tab")
    expect(links.first).to_be_focused()

    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_be_focused()
    expect(links).to_have_count(0)
    # It closes an open menu only, and the button still opens and closes it
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")
    button.click()
    expect(links).to_have_count(3)
    button.click()
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(links).to_have_count(0)


def test_escape_closes_the_menu_wherever_the_focus_is(people, open_page, alice):
    page = open_page(alice, "/matches", viewport=PHONE)
    expect(page.locator(MATCH_NAMES).first).to_be_visible()
    button = page.get_by_role("button", name="Menu")
    search = page.get_by_role("textbox", name="Search matches")
    button.click()
    # Safari gives the focus to nothing when a button is clicked
    button.blur()
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(page.locator("body")).to_be_focused()

    button.click()
    search.focus()
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(search).to_be_focused()

    # The first Escape is for the dialog
    button.click()
    page.get_by_role("button", name="Unmatch carol").focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("alertdialog")
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(button).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")


def test_escape_closes_the_suggestions_before_the_menu(people, open_page, alice):
    page = open_page(alice, "/profile-setup", viewport=PHONE)
    expect(page.locator(".skill-tag").first).to_be_visible()
    button = page.get_by_role("button", name="Menu")
    button.click()
    suggest(page)
    page.keyboard.press("Escape")
    expect(page.locator("[role=option]")).to_have_count(0)
    expect(button).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")


def open_long_page(fake, open_page, alice, size):
    for number in range(8):
        matched(fake, alice, fake.add_user(f"match{number}@example.com", f"match{number}"))
    page = open_page(alice, "/matches", viewport=size)
    expect(page.locator(MATCH_NAMES)).to_have_count(8)
    settle(page)
    return page


LONG_PAGE_SIZES = {"desktop": {"width": 1280, "height": 720}, "zoomed in": ZOOMED_IN}


@pytest.mark.parametrize("size", LONG_PAGE_SIZES)
def test_the_menu_bar_never_covers_what_has_the_focus(fake, open_page, alice, size):
    page = open_long_page(fake, open_page, alice, LONG_PAGE_SIZES[size])
    page.get_by_role("button", name="Unmatch").last.focus()
    bar = page.get_by_role("navigation").bounding_box()
    for _ in range(15):
        page.keyboard.press("Shift+Tab")
        settle(page)
        assert page.evaluate("document.activeElement.getBoundingClientRect().top") >= bar["height"]
    expect(page.locator(MATCH_NAMES).first).to_be_focused()


@pytest.mark.parametrize("size", LONG_PAGE_SIZES)
def test_the_page_keeps_its_place_while_the_focus_is_in_the_menu_bar(fake, open_page, alice, size):
    page = open_long_page(fake, open_page, alice, LONG_PAGE_SIZES[size])
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    place = page.evaluate("scrollY")
    assert place > 0
    # The bar is always in view, so there is no need to scroll to it
    for name in ("Skip to content", "SkillSwap"):
        page.keyboard.press("Tab")
        expect(page.get_by_role("link", name=name)).to_be_focused()
        settle(page)
        assert page.evaluate("scrollY") == place


def test_logout_is_a_button(people, open_page, alice):
    page = open_page(alice, "/matches")
    expect(page.locator(MATCH_NAMES).first).to_be_visible()
    page.get_by_role("button", name="Logout").focus()
    page.keyboard.press("Space")
    expect(page).to_have_url(re.compile(r"^http://[^/]+/$"))


def test_what_a_screen_reader_finds_on_the_swipe_page(people, open_page, alice):
    page = SWIPE(open_page, alice)
    # These and nothing else, in this order
    expect(page.get_by_role("main")).to_match_aria_snapshot("""
        - main:
          - /children: deep-equal
          - heading "Discover" [level=1]
          - status
          - group "bob":
            - heading "bob" [level=2]
            - paragraph: I write software.
            - paragraph: Can teach you Python, and wants to learn Guitar from you
            - heading "Can Teach" [level=3]
            - text: Python Go
            - heading "Wants to Learn" [level=3]
            - text: Guitar Chess
            - button "Report bob": Report
          - button "Pass": ❌
          - button "Like": ✅
    """)


def test_what_a_screen_reader_finds_on_the_profile_page(people, open_page, alice):
    page = PROFILE(open_page, alice)
    expect(page.get_by_role("main")).to_match_aria_snapshot("""
        - main:
          - /children: deep-equal
          - heading "Your Profile" [level=1]
          - heading "alice" [level=2]
          - paragraph: alice@example.com
          - paragraph: I play the guitar.
          - heading "Skills I Can Teach" [level=3]
          - text: Guitar Cooking
          - heading "Skills I Want to Learn" [level=3]
          - text: Python
          - link "Edit Profile"
    """)


@pytest.mark.parametrize("button, direction", [("Like", "like"), ("Pass", "pass")])
def test_a_swipe_says_who_is_next(fake, open_page, alice, bob, carol, button, direction):
    save_profile(carol.id, "", teach_skills=[], learn_skills=[])
    page = open_swipe_on(open_page, alice, bob)
    status = page.get_by_role("status")
    # The page itself says who is on the first card
    expect(page.get_by_role("group", name="bob")).to_be_visible()
    expect(status).to_have_text("")
    save_profile(alice.id, "", teach_skills=["Guitar"], learn_skills=["Python"])
    save_profile(carol.id, "", teach_skills=[], learn_skills=["Guitar"])

    swipe = page.get_by_role("button", name=button)
    swipe.focus()
    page.keyboard.press("Enter")
    expect(status).to_have_text("Next: carol. Wants to learn Guitar from you")
    expect(page.get_by_role("group", name="carol")).to_be_visible()
    # Ready for the next swipe
    expect(swipe).to_be_focused()

    # The buttons are turned off when nobody is left, so the focus goes to the card, which says so
    page.keyboard.press("Enter")
    expect(page.get_by_role("group", name=NOBODY_LEFT)).to_be_focused()
    expect(swipe).to_be_disabled()
    expect(swipe).to_have_css("opacity", "0.5")
    expect(status).to_have_text("")
    assert [(row["swiped_id"], row["direction"]) for row in fake.rows("swipes", swiper_id=alice.id)] == [
        (bob.id, direction), (carol.id, direction)]
    assert error_alerts(page) == []


def test_a_swipe_that_is_not_saved_does_not_say_who_is_next(fake, open_page, alice, bob, carol):
    page = open_swipe_on(open_page, alice, bob)
    fail_swipe_requests(page, "POST")
    page.get_by_role("button", name="Like").click()
    alert = page.get_by_role("alert")
    expect(alert).to_have_text("Something went wrong (error 500)")
    # Bob is on the card again, which is no news
    expect(page.get_by_role("button", name="Report bob")).to_be_enabled()
    page.wait_for_timeout(300)
    expect(page.locator("[role=status]")).to_have_text("")
    expect(alert).to_be_visible()

    # Somebody else can come next all the same, such as when another tab has saved a swipe
    page.unroute("**/api/swipe")
    fake.insert("swipes", {"swiper_id": alice.id, "swiped_id": bob.id, "direction": "pass"})
    page.get_by_role("button", name="Like").click()
    expect(page.get_by_role("status")).to_have_text("Next: carol")


@pytest.mark.parametrize("button", ["Like", "Pass"])
def test_an_enter_that_is_held_down_swipes_once(fake, open_page, alice, bob, carol, button):
    page = open_swipe_on(open_page, alice, bob)
    page.get_by_role("button", name=button).focus()
    page.keyboard.down("Enter")
    expect(page.locator("#profile-name")).to_have_text("carol")
    for _ in range(4):
        # Playwright sends the repeated key presses of a key that is still down
        page.keyboard.down("Enter")
        page.wait_for_timeout(200)
    page.keyboard.up("Enter")
    page.wait_for_timeout(500)
    expect(page.locator("#profile-name")).to_have_text("carol")
    assert len(fake.rows("swipes", swiper_id=alice.id)) == 1
    page.keyboard.press("Enter")
    expect(page.locator("#swipe-card")).to_contain_text(NOBODY_LEFT)


def test_the_focus_goes_to_the_card_after_a_report_of_the_last_person(fake, open_page, alice, bob):
    page = open_swipe_on(open_page, alice, bob)
    report_button(page, "bob").click()
    send_report(page, "bob", "spam")
    expect(page.get_by_role("group", name=NOBODY_LEFT)).to_be_focused()


def old_swipe_page(page):
    """Serves swipe.html with the match popup it had before this was a dialog, as a browser may have it in its cache"""
    template = (main.TEMPLATES_DIR / "swipe.html").read_text()
    start, end = template.index("<dialog"), template.index("</dialog>") + len("</dialog>")
    old_page = template[:start] + """<div class="match-popup-overlay" id="match-overlay">
    <div class="match-popup">
      <div style="font-size: 3rem;">🎉</div>
      <h2>It's a Match!</h2>
      <p id="match-desc" style="margin-bottom: 12px;"></p>
      <a href="/chat" class="btn btn-primary" id="match-chat-link">Send a Message</a>
      <button class="btn btn-outline" id="btn-keep-swiping">Keep Swiping</button>
    </div>
  </div>""" + template[end:]
    page.route(lambda url: urlparse(url).path == "/swipe",
               lambda route: route.fulfill(content_type="text/html", body=old_page))


def standard_dialogs(page):
    """Lets a dialog open with the focus on its first link, as the HTML standard has it. Chromium takes a text
    before it that Tab does not stop at."""
    page.add_init_script("""
        const { showModal } = HTMLDialogElement.prototype;
        HTMLDialogElement.prototype.showModal = function () {
          showModal.call(this);
          this.querySelector("a").focus();
        };
    """)


@pytest.mark.parametrize("prepare", [None, standard_dialogs, old_swipe_page],
                         ids=["new page", "standard dialogs", "older copy of the page"])
def test_the_match_popup_keeps_the_keyboard_until_it_closes(fake, open_page, alice, bob, carol, prepare):
    like(fake, bob, alice)
    page = open_swipe_on(open_page, alice, bob, before_load=prepare)
    popup = page.get_by_role("dialog", name="It's a Match!")
    expect(popup).to_have_count(0)
    like_button = page.get_by_role("button", name="Like")
    like_button.focus()
    page.keyboard.down("Enter")
    expect(popup).to_be_visible()
    # A screen reader reads the text that has the focus. It has no ring, since it is no button.
    text = popup.get_by_text("You and bob can now message each other")
    expect(text).to_be_focused()
    expect(text).to_have_css("outline-style", "none")
    # The Enter of the like is still held down. It and another one once liked
    # Carol, whom the popup hides from view.
    page.keyboard.down("Enter")
    page.keyboard.up("Enter")
    page.keyboard.press("Enter")
    page.wait_for_timeout(600)
    expect(page.locator("#profile-name")).to_have_text("carol")
    expect(popup).to_be_visible()
    expect(page.locator("[role=status]")).to_have_text("")

    stops = set()
    for _ in range(6):
        page.keyboard.press("Tab")
        stops.add(page.evaluate("document.activeElement.closest('dialog') ? document.activeElement.textContent : ''"))
    # Between the last one and the first one, the focus can be on the browser itself
    assert stops - {""} == {"Send a Message", "Keep Swiping"}

    page.keyboard.press("Escape")
    expect(popup).to_have_count(0)
    expect(like_button).to_be_focused()
    expect(page.get_by_role("status")).to_have_text("Next: carol")
    assert fake.rows("swipes", swiper_id=alice.id, swiped_id=carol.id) == []
    assert error_alerts(page) == []


def test_an_older_copy_of_the_page_shows_the_popup_only_after_a_match(people, open_page, alice):
    # Back can bring an older copy of the page and of its script, which come from the browser's cache then
    def without_script(page):
        old_swipe_page(page)
        page.route("**/static/swipe.js", lambda route: route.fulfill(content_type="text/javascript", body=""))

    page = open_page(alice, "/swipe", before_load=without_script)
    popup = page.get_by_role("heading", name="It's a Match!")
    expect(page.get_by_role("heading", name="Discover")).to_be_visible()
    expect(popup).to_have_count(0)
    # What the older script did after a match
    page.evaluate("document.getElementById('match-overlay').classList.add('show')")
    expect(popup).to_be_in_viewport()
    assert page.locator(POPUP).bounding_box() == {"x": 0, "y": 0, **page.viewport_size}


def test_the_second_click_of_a_slow_double_click_on_like_keeps_the_match_popup_open(fake, open_page, alice, bob):
    like(fake, bob, alice)
    page = open_swipe_on(open_page, alice, bob)
    page.get_by_role("button", name="Like").click()
    popup = page.get_by_role("dialog", name="It's a Match!")
    expect(popup).to_be_visible()
    # On many screens this link opens right under the pointer
    link = popup.get_by_role("link", name="Send a Message")
    settle(page)
    second_click(page, link)
    page.wait_for_timeout(300)
    expect(page).to_have_url(re.compile("/swipe$"))
    expect(popup).to_be_visible()
    link.click()
    expect(page).to_have_url(re.compile(r"/chat\?username=bob$"))


@pytest.mark.parametrize("serve_page", [None, old_swipe_page], ids=["new page", "older copy of the page"])
def test_the_match_popup_is_in_the_middle_of_the_page(fake, open_page, alice, bob, serve_page):
    like(fake, bob, alice)
    page = open_swipe_on(open_page, alice, bob, before_load=serve_page)
    page.click("#btn-like")
    expect(page.locator(POPUP)).to_be_visible()
    settle(page)
    box, viewport = page.locator(POPUP).bounding_box(), page.viewport_size
    assert abs(box["x"] + box["width"] / 2 - viewport["width"] / 2) <= 1
    assert abs(box["y"] + box["height"] / 2 - viewport["height"] / 2) <= 1
    # The page behind it is darker
    backdrop = "(popup) => getComputedStyle(popup, '::backdrop').backgroundColor"
    assert page.locator(POPUP).evaluate(backdrop) == "rgba(0, 0, 0, 0.6)"


def test_a_failure_behind_the_match_popup_is_told_once_the_popup_closes(fake, open_page, alice, bob):
    like(fake, bob, alice)
    page = open_swipe_on(open_page, alice, bob)
    fail_swipe_requests(page, "GET")
    page.get_by_role("button", name="Like").focus()
    page.keyboard.press("Enter")
    expect(page.locator(POPUP)).to_be_visible()
    retry = page.locator("button", has_text="Try again")
    expect(retry).to_be_visible()
    page.wait_for_timeout(300)
    expect(retry).not_to_be_focused()
    # Nobody would see or hear it behind the popup
    assert error_alerts(page) == []
    page.keyboard.press("Escape")
    expect(retry).to_be_focused()
    expect(page.get_by_role("alert")).to_have_text("Something went wrong (error 500)")


def test_the_chat_says_who_wrote_each_message(people, open_page, alice):
    page = open_page(alice, "/chat?username=carol")
    bubbles = page.get_by_role("log", name="Messages with carol").locator("> *")
    expect(bubbles).to_have_text([re.compile("^carol said: Hi Alice"),
                                  re.compile("^You said: Hello Carol, guitar on Friday")])
    # Only for screen readers, since the side and the colour of a bubble show it
    for label in page.get_by_text(re.compile(" said: $")).all():
        box = label.bounding_box()
        assert box["width"] <= 1 and box["height"] <= 1


def test_a_long_conversation_scrolls_with_the_keyboard(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    for number in range(20):
        message(fake, bob, alice, f"question {number}")
        message(fake, alice, bob, f"answer {number}")
    page = open_page(alice, "/chat?username=bob")
    messages = page.get_by_role("log")
    expect(page.locator(BUBBLES)).to_have_count(40)
    # Only the list scrolls. The names for screen readers in it could make the page as long as the list.
    page_fits = "document.documentElement.scrollHeight <= innerHeight"
    assert page.evaluate(page_fits)
    messages.evaluate("(list) => { list.scrollTop = 0; }")
    assert page.evaluate(page_fits)

    # Chromium stops at every list that scrolls, other browsers only at one that says so
    expect(messages).to_have_attribute("tabindex", "0")
    page.get_by_role("textbox", name="Message").focus()
    page.keyboard.press("Shift+Tab")
    expect(messages).to_be_focused()
    page.keyboard.press("End")
    page.wait_for_function("document.getElementById('message-list').scrollTop > 500")


def test_the_chat_has_room_for_messages_when_zoomed_in(fake, open_page, alice, bob):
    # A long name takes several lines above the messages
    other = fake.add_user("long@example.com", "the-best-guitar-teacher-of-the-whole-wide-world")
    for user in (bob, other):
        matched(fake, alice, user)
        message(fake, user, alice, "Hi Alice")
        page = open_page(alice, f"/chat?username={user.username}", viewport=ZOOMED_IN)
        bubble = page.locator(BUBBLES)
        expect(bubble).to_have_count(1)
        assert page.locator("#message-list").bounding_box()["height"] >= bubble.bounding_box()["height"]


@pytest.mark.parametrize("size", SIDEWAYS, ids=lambda size: f"{size['width']} by {size['height']}")
def test_the_message_field_is_in_view_on_a_phone_held_sideways(people, open_page, alice, size):
    page = open_page(alice, "/chat?username=carol", viewport=size)
    expect(page.locator(BUBBLES)).to_have_count(2)
    expect(page.get_by_role("textbox", name="Message")).to_be_in_viewport(ratio=1)
    expect(page.get_by_role("button", name="Send")).to_be_in_viewport(ratio=1)


def test_a_search_says_how_many_matches_it_found(people, open_page, alice):
    page = open_matches(open_page, alice)
    rows = page.get_by_role("list").get_by_role("listitem")
    expect(rows).to_have_count(2)
    page.clock.pause_at(page.evaluate("Date.now()") / 1000 + 1)
    status = page.get_by_role("status")
    search = page.get_by_role("textbox", name="Search matches", exact=True)
    for text, found, said in [("ca", 1, "1 match found"), ("a", 2, "2 matches found"), ("zz", 0, "0 matches found")]:
        before = status.text_content()
        search.fill("")
        # Not with every letter, only once the typing pauses
        for letter in text:
            page.clock.run_for(499)
            search.press_sequentially(letter)
        expect(rows).to_have_count(found)
        page.clock.run_for(499)
        expect(status).to_have_text(before)
        page.clock.run_for(1)
        expect(status).to_have_text(said)
        expect(page.get_by_text("No matches found.")).to_be_visible(visible=found == 0)
        # There is no list with nothing in it
        expect(page.get_by_role("list")).to_have_count(1 if found else 0)


def test_without_matches_there_is_no_empty_list(open_page, alice):
    held = []
    page = open_page(alice, "/matches", before_load=lambda page: held.append(hold(page, "GET", "/api/matches")))
    wait_for(page, held[0])
    # Only a search can find nothing
    none_found = page.get_by_text("No matches found.")
    expect(none_found).to_have_count(1)
    expect(none_found).to_be_hidden()
    held[0][0].fallback()
    expect(page.get_by_text("No matches for now. Swipe more!")).to_be_visible()
    expect(page.get_by_role("list")).to_have_count(0)
    page.get_by_role("textbox", name="Search matches").fill("carol")
    expect(none_found).to_be_hidden()


def test_the_button_that_removes_a_skill_is_large_enough_and_takes_one_skill(fake, open_page, alice):
    # As wide as each other, so that the second click of a double click lands on
    # the button of the next skill
    save_profile(alice.id, "", teach_skills=["Salsa 1", "Salsa 2", "Salsa 3"], learn_skills=[])
    page = open_profile_setup(open_page, alice)
    tags = page.locator("#teach-skills-container .skill-tag")
    button = page.get_by_role("button", name="Remove Salsa 1")
    box = button.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24
    button.dblclick()
    expect(tags).to_have_text(["Salsa 2 ×", "Salsa 3 ×"])
    page.wait_for_timeout(550)
    page.get_by_role("button", name="Remove Salsa 2").click()
    expect(tags).to_have_text(["Salsa 3 ×"])


def test_clicks_in_a_row_remove_one_skill_each_unless_they_are_double_clicks(fake, open_page, alice):
    skills = ["Salsa 1", "Salsa 2", "Salsa 3", "Salsa 4", "Salsa 5"]
    save_profile(alice.id, "", teach_skills=skills, learn_skills=[])
    page = open_profile_setup(open_page, alice)
    box = page.get_by_role("button", name="Remove Salsa 1").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.evaluate("Object.defineProperty(Event.prototype, 'timeStamp', { get: () => window.clickTime })")
    # When each click comes, which number the browser gives it in a row of quick ones, and how many skills it removes
    for milliseconds, number, removes in [
            (1000, 1, 1),
            # As slow as a double click can be, and then too slow for one. Someone can
            # have set the computer to count such clicks as a double click all the same.
            (1499, 2, 0), (1500, 3, 1),
            # On some phones every tap of a double tap counts as a first one
            (3000, 1, 1), (3200, 1, 0), (5000, 1, 1)]:
        page.evaluate("(time) => { window.clickTime = time; }", milliseconds)
        page.mouse.down(click_count=number)
        page.mouse.up(click_count=number)
        skills = skills[removes:]
        expect(page.locator("#teach-skills-container .skill-tag")).to_have_text([f"{skill} ×" for skill in skills])


def test_an_enter_that_is_held_down_removes_one_skill(fake, open_page, alice):
    save_profile(alice.id, "", teach_skills=["Go", "Rust", "Chess"], learn_skills=[])
    page = open_profile_setup(open_page, alice)
    tags = page.locator("#teach-skills-container .skill-tag")
    page.get_by_role("button", name="Remove Go").focus()
    for _ in range(4):
        # Playwright sends the repeated key presses of a key that is still down
        page.keyboard.down("Enter")
    page.keyboard.up("Enter")
    expect(tags).to_have_text(["Rust ×", "Chess ×"])
    page.keyboard.press("Enter")
    expect(tags).to_have_text(["Chess ×"])


@pytest.mark.parametrize("path, fields", [
    ("/login", {"Email": "username", "Password": "current-password"}),
    ("/signup", {"Username": "nickname", "Email": "username", "Password": "new-password",
                 "Confirm Password": "new-password"}),
])
def test_the_browser_can_fill_in_the_forms(open_page, path, fields):
    # People log in with their email address, so that is what a password manager saves as the username
    page = open_form(open_page, path)
    for label, purpose in fields.items():
        expect(page.get_by_label(label, exact=True)).to_have_attribute("autocomplete", purpose)


@pytest.mark.parametrize("path", ["/login", "/signup"])
def test_a_form_sent_before_its_script_runs_puts_nothing_in_the_address(open_page, path):
    page = open_page(None, path, before_load=lambda page: page.route("**/static/*.js", lambda route: route.abort()))
    for field in page.locator("input").all():
        field.fill("secret@example.com")
    with page.expect_navigation():
        page.click("button[type=submit]")
    assert "secret" not in page.url


@pytest.mark.parametrize("path, fields, wrong, error", [
    ("/login", {}, "Email", "Please enter your email"),
    ("/login", {"email": "a@example.com"}, "Password", "Please enter your password"),
    ("/signup", {}, "Username", "Please enter a username"),
    ("/signup", {"username": "newcomer", "email": "a@example.com", "password": "secret1",
                 "confirm_password": "secret2"}, "Confirm Password", "Passwords do not match"),
])
def test_the_focus_goes_to_the_first_field_that_is_wrong(open_page, path, fields, wrong, error):
    page = open_form(open_page, path)
    submit(page, **fields)
    field = page.get_by_label(wrong, exact=True)
    expect(field).to_be_focused()
    expect(field).to_have_accessible_description(error)


@pytest.mark.parametrize("path, fields, wrong, error", [
    ("/login", {"email": "a@example.com"}, "Password", "Please enter your password"),
    ("/signup", {"username": "newcomer", "email": "a@example.com", "password": "secret1",
                 "confirm-password": "secret2"}, "Confirm Password", "Passwords do not match"),
    ("/signup", {"username": "newcomer", "email": "a@example.com", "password": "secret1",
                 "confirm-password": "secret1"}, "Username",
     "That username is taken or cannot be used. Please choose another one"),
])
def test_an_error_is_read_after_enter_in_its_own_field(open_page, path, fields, wrong, error):
    page = open_form(open_page, path)
    page.evaluate("window.supabaseStubSignUp = { error: 'Database error saving new user' }")
    for name, value in fields.items():
        page.fill(f"#{name}", value)
    field = page.get_by_label(wrong, exact=True)
    alert = page.get_by_role("alert")
    for _ in range(2):
        field.press("Enter")
        # The focus is on the field already, which says nothing to a screen reader
        expect(field).to_be_focused()
        expect(alert).to_have_text(error)
        expect(field).to_have_accessible_description(error)
        # A new alert each time, since screen readers read one as it appears
        alert.evaluate("(element) => element.append('seen')")
    # From elsewhere the focus moves, and the error is read with the field only
    page.locator("button[type=submit]").click()
    expect(field).to_be_focused()
    expect(field).to_have_accessible_description(error)
    expect(alert).to_have_count(0)


def test_an_error_in_the_report_dialog_is_read_after_enter(fake, open_page, alice, bob):
    page = open_swipe_on(open_page, alice, bob)
    report_button(page, "bob").click()
    dialog = report_dialog(page, "bob")
    expect(dialog.get_by_role("radio").first).to_be_focused()
    page.keyboard.press("Enter")
    # The dialog has another alert, for a report that could not be sent
    expect(dialog.get_by_role("alert").filter(has_text="Choose why you are reporting them.")).to_have_count(1)


def test_a_wrong_field_shows_that_it_has_the_focus(open_page):
    page = open_form(open_page, "/login")
    submit(page)
    expect(page.locator("#email")).to_be_focused()
    settle(page)

    def ring(field):
        # Just outside the edge, which is red with and without the focus
        box = page.locator(field).bounding_box()
        return {"name": field, "box": [box["x"] - 3, box["y"] + 10, 1, 10], "colors": ["rgb(255, 255, 255)"],
                "opacity": 1, "needed": 3}

    # Only the other field has nothing around it that stands out from the white card
    assert faint_parts(page, [ring("#email"), ring("#password")]) == ["#password (1.0 instead of 3)"]


@pytest.mark.parametrize("kind, role, seconds", [("error", "alert", 8), ("success", "status", 3)])
def test_a_toast_stays_long_enough_to_read(people, open_page, alice, kind, role, seconds):
    page = open_page(alice, "/profile", before_load=stop_clock)
    expect(page.locator(".skill-tag").first).to_be_visible()
    page.evaluate("(kind) => showAlert('Something happened', kind)", kind)
    toast = page.get_by_role(role)
    expect(toast).to_have_text("Something happened")
    page.clock.run_for(seconds * 1000 - 1)
    page.wait_for_timeout(500)
    expect(toast).to_be_visible()
    page.clock.run_for(1)
    expect(toast).to_have_count(0)


def test_a_new_try_takes_away_the_error_of_the_last_one(fake, open_page, alice, bob, carol):
    matched(fake, alice, bob)
    alert = ".alert-toast.alert-error"

    page = open_page(alice, "/chat?username=bob")
    expect(page.get_by_text("Say hello")).to_be_visible()
    page.route("**/api/chat", lambda route: route.abort() if route.request.method == "POST" else route.fallback())
    field = page.get_by_role("textbox", name="Message")
    field.fill("Hi Bob")
    field.press("Enter")
    expect(page.locator(alert)).to_be_visible()
    held = hold(page, "POST", "/api/chat")
    field.press("Enter")
    wait_for(page, held)
    # At once, and not only when its time is up
    assert page.locator(alert).count() == 0

    page = open_page(alice, "/swipe", before_load=lambda page: fail_swipe_requests(page, "GET"))
    expect(page.locator(alert)).to_be_visible()
    held = hold(page, "GET", "/api/swipe")
    page.get_by_role("button", name="Try again").click()
    wait_for(page, held)
    assert page.locator(alert).count() == 0

    page = open_form(open_page, "/login")
    submit(page, email="a@example.com", password="secret1")
    expect(page.locator(alert)).to_be_visible()
    submit(page, password="")
    expect(page.locator("#password-error")).to_be_visible()
    assert page.locator(alert).count() == 0


def test_other_news_stays_when_something_is_sent(fake, open_page, alice, bob):
    matched(fake, alice, bob)
    page = open_page(alice, "/chat?username=bob")
    expect(page.get_by_text("Say hello")).to_be_visible()
    show_toast("success")(page)
    field = page.get_by_role("textbox", name="Message")
    field.fill("Hi Bob")
    field.press("Enter")
    expect(page.locator(BUBBLES)).to_have_count(1)
    expect(page.locator(".alert-success")).to_be_visible()


def test_a_toast_does_not_keep_the_pointer_from_the_page(people, open_page, alice):
    page = SWIPE(open_page, alice)
    show_toast("error")(page)
    settle(page)
    link = page.get_by_role("link", name="Matches")
    # Over the link to the matches
    box = link.bounding_box()
    page.add_style_tag(content=f".alert-toast {{ top: {box['y']}px !important; left: {box['x']}px !important; }}")
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(page).to_have_url(re.compile("/matches$"))


def test_news_is_read_once(fake, open_page, alice, bob, carol):
    # What a toast says is in the status of the page too, so the toast is for the eyes only
    page = open_swipe_on(open_page, alice, bob)
    report_button(page, "bob").click()
    send_report(page, "bob", "spam")
    expect(page.locator(".alert-success")).to_be_visible()
    expect(page.get_by_role("status")).to_have_text("Thanks for reporting bob. You will not see them in Swipe again.")
    expect(page.locator(".alert-success")).to_have_attribute("aria-hidden", "true")


def test_nothing_moves_for_people_who_ask_for_less_motion(fake, open_page, alice, bob):
    like(fake, bob, alice)
    longest = """() => Math.max(...[...document.querySelectorAll("*")].flatMap((element) => {
        const { animationDuration, transitionDuration } = getComputedStyle(element);
        return [...animationDuration.split(","), ...transitionDuration.split(",")].map(parseFloat);
    }))"""
    page = open_swipe_on(open_page, alice, bob)
    assert page.evaluate(longest) >= 0.3

    page.emulate_media(reduced_motion="reduce")
    page.click("#btn-like")
    expect(page.locator(POPUP)).to_be_visible()
    page.evaluate("showAlert('Something happened')")
    assert page.evaluate(longest) < 0.001
    # A toast leaves the page when its animation has ended
    expect(page.locator(".alert-toast")).to_have_count(0)


@pytest.mark.parametrize("state, framed", {
    "login": [".card", ".btn"],
    "swipe": [".swipe-card", "#btn-pass", "#btn-like"],
    "swipe, match": [POPUP, "#match-chat-link", "#btn-keep-swiping"],
    "matches, unmatch dialog": [".match-item", ".unmatch-btn", ".confirm-dialog", ".confirm-dialog .btn-danger"],
    "matches, menu open": [".hamburger", "#logout-btn"],
    "chat, error toast": [".alert-toast", "#send-btn", ".message-sent", ".message-received"],
    "profile": [".skill-tag"],
    "profile setup": [".tag-remove", "#bio"],
}.items())
def test_high_contrast_modes_frame_what_a_background_sets_apart(people, open_page, alice, state, framed):
    page = STATES[state](lambda *args, **options: open_page(*args, forced_colors="active", **options), alice)
    for selector in framed:
        assert page.locator(selector).first.evaluate("""(element) => {
            const { borderTopStyle, borderTopWidth, outlineStyle, outlineWidth } = getComputedStyle(element);
            return (borderTopStyle === "solid" && parseFloat(borderTopWidth) >= 1)
                || (outlineStyle === "solid" && parseFloat(outlineWidth) >= 1);
        }"""), selector
    if state == "matches, menu open":
        expect(page.get_by_role("navigation")).to_have_css("border-bottom-width", "1px")


def test_high_contrast_modes_show_which_skills_fit(people, open_page, alice):
    page = open_page(alice, "/swipe", forced_colors="active")
    shared = page.locator(".skill-tag-shared")
    expect(shared).to_have_text(["Python", "Guitar"])
    # Every skill has a border of one pixel there
    for skill in shared.all():
        expect(skill).to_have_css("outline-style", "solid")
        expect(skill).to_have_css("outline-width", "2px")


def test_high_contrast_modes_show_which_field_has_the_focus(open_page):
    # The outline has no colour until such a mode gives it one
    page = open_form(open_page, "/login")
    email, password = page.locator("#email"), page.locator("#password")
    no_colour = "rgba(0, 0, 0, 0)"
    expect(password).to_have_css("outline-color", no_colour)
    email.focus()
    expect(email).to_have_css("outline-width", "2px")
    expect(email).to_have_css("outline-color", no_colour)
    page.emulate_media(forced_colors="active")
    expect(email).not_to_have_css("outline-color", no_colour)
    expect(password).to_have_css("outline-width", "0px")
