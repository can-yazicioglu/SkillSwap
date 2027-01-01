"""Checks that people can use the pages with a screen reader, with the keyboard alone and with weaker eyesight."""
import re

import pytest
from playwright.sync_api import expect

from backend.database import save_profile
from test_browser import (BUBBLES, MATCH_NAMES, like, matched, message, open_swipe_on, report_button, send_report,
                          stop_clock)

PHONE = {"width": 390, "height": 844}
# What is left of a screen of 1280 by 1024 when someone zooms in to 400 percent
ZOOMED_IN = {"width": 320, "height": 256}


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


SWIPE = visit("/swipe", ".swipe-fit")
PROFILE = visit("/profile", ".skill-tag")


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
