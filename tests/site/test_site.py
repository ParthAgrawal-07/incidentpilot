"""The built public site in a real browser: what jsdom cannot show (ADR-0070).

Every test also fails on anything the browser complains about, such as a style that the
Content-Security-Policy blocks. Pictures of the pages land in test-results/ (kept by CI).
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, BrowserContext, ConsoleMessage, Page, expect

from tools.site_shots import SITE, StandIn, site_running

REPORT = f"{SITE}/run?example=orders-time-out"
PICTURES = Path("test-results/site")


@pytest.fixture(scope="session", autouse=True)
def site() -> Iterator[None]:
    with site_running():
        yield


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, Any]) -> dict[str, Any]:
    return {**browser_context_args, "viewport": {"width": 1180, "height": 900}}


@pytest.fixture(autouse=True)
def no_complaints(context: BrowserContext) -> Iterator[None]:
    complaints: list[str] = []

    def heard(message: ConsoleMessage) -> None:
        # The stand-in API answers 404 to what it does not know.
        if message.type == "error" and not message.text.startswith("Failed to load resource"):
            complaints.append(message.text)

    context.on("console", heard)
    context.on("weberror", lambda e: complaints.append(str(e.error)))
    yield
    assert complaints == []


def test_the_palette_goes_anywhere_from_the_keyboard(page: Page) -> None:
    page.goto(REPORT)
    page.wait_for_load_state("networkidle")
    page.keyboard.press("Control+k")
    box = page.get_by_role("combobox")
    expect(box).to_be_focused()
    page.keyboard.type("how often")
    page.screenshot(path=PICTURES / "palette-search.png")
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{SITE}/#accuracy")
    expect(page.get_by_role("dialog")).to_have_count(0)
    # The new page listens a moment after its address shows.
    for _ in range(10):
        page.keyboard.press("Control+k")
        if box.is_visible():
            break
        page.wait_for_timeout(100)
    expect(box).to_have_value("")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)


def test_the_tour_shows_each_part_and_is_offered_once(page: Page) -> None:
    page.goto(REPORT)
    expect(page.get_by_text("First time here?")).to_be_visible()
    page.get_by_role("button", name="Show me around").click()
    card = page.get_by_role("dialog")
    for number in range(1, 6):
        expect(card).to_contain_text(f"{number} of 5")
        expect(card).to_be_in_viewport(ratio=1)
        expect(page.locator("[data-toured]")).to_be_in_viewport()
        if number == 2:
            page.wait_for_timeout(600)  # the page may still be moving
            page.screenshot(path=PICTURES / "tour.png")
        card.get_by_role("button", name=re.compile("Next|Done")).click()
    expect(card).to_have_count(0)
    page.reload()
    expect(page.get_by_role("button", name="Show me around")).to_be_visible()
    expect(page.get_by_text("First time here?")).to_have_count(0)


def test_an_address_opens_one_observation(page: Page) -> None:
    page.goto(f"{REPORT}#ev-3")
    expect(page.locator("details#ev-3")).to_have_attribute("open", "")
    expect(page.locator("details#ev-3 summary")).to_be_in_viewport()


def test_a_picked_failure_is_still_picked_after_a_refresh(page: Page) -> None:
    page.goto(SITE)
    page.locator("input[type=radio][value=stock-is-slow]").check(force=True)
    page.reload()
    expect(page.locator("input[type=radio][value=stock-is-slow]")).to_be_checked()


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("width", [1180, 360])
@pytest.mark.parametrize(
    ("name", "path"),
    [("home", "/"), ("report", "/run?example=orders-time-out"), ("history", "/history")],
)
def test_nothing_is_wider_than_the_screen(
    browser: Browser, name: str, path: str, width: int, theme: str
) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": 800},
        extra_http_headers={"Cookie": f"__Host-incidentpilot=x; theme={theme}"},
    )
    page = context.new_page()
    page.goto(SITE + path)
    page.wait_for_load_state("networkidle")
    overflow = page.evaluate("document.documentElement.scrollWidth - innerWidth")
    page.screenshot(path=PICTURES / f"{name}-{theme}-{width}.png", full_page=True)
    page.keyboard.press("Control+k")
    expect(page.get_by_role("combobox")).to_be_in_viewport(ratio=1)
    page.screenshot(path=PICTURES / f"palette-{name}-{theme}-{width}.png")
    context.close()
    assert overflow <= 0


def test_the_form_for_an_own_incident_works_on_a_phone(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = {"email": "you@example.org", "own_incidents": True}
    monkeypatch.setitem(StandIn.answers, "/v1/account", person)
    context = browser.new_context(
        viewport={"width": 390, "height": 844},
        extra_http_headers={"Cookie": "__Host-incidentpilot=x"},
    )
    page = context.new_page()
    page.goto(f"{SITE}/investigate")
    page.get_by_role("button", name="Fill in an example incident").click()
    expect(page.get_by_label("Logs", exact=True)).to_have_value(re.compile("fee_percent"))
    page.get_by_role("button", name="Investigate", exact=True).click()
    expect(page.get_by_label("Groq API key")).to_be_focused()
    wide = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
    assert not wide
    page.screenshot(path=PICTURES / "investigate-phone.png", full_page=True)
    context.close()


def test_a_new_person_adds_a_file_and_needs_no_key(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = {"email": "you@example.org", "own_incidents": True}
    plan = {"plan": "free", "per_month": 10, "used": 0, "free": True, "key_needed": False}
    monkeypatch.setitem(StandIn.answers, "/v1/account", person)
    monkeypatch.setitem(StandIn.answers, "/v1/account/plan", plan)
    context = browser.new_context(
        viewport={"width": 1180, "height": 900},
        extra_http_headers={"Cookie": "__Host-incidentpilot=x"},
    )
    page = context.new_page()
    page.goto(f"{SITE}/investigate")
    with page.expect_file_chooser() as chooser:
        page.get_by_role("button", name="Add a file for logs").click()
    lines = ("INFO fine\n" * 30_000) + "ERROR it broke\n"
    log = {"name": "app.log", "mimeType": "text/plain", "buffer": lines.encode()}
    chooser.value.set_files(log)  # type: ignore[arg-type]
    expect(page.get_by_text("app.log is long")).to_be_visible()
    expect(page.get_by_label("Logs", exact=True)).to_have_value(re.compile("ERROR it broke"))
    expect(page.get_by_label("Groq API key")).to_have_count(0)
    page.screenshot(path=PICTURES / "investigate-free.png", full_page=True)
    context.close()


def test_own_incidents_are_not_offered_while_they_are_off(page: Page) -> None:
    page.goto(SITE)
    expect(page.get_by_role("link", name="Investigate")).to_have_count(0)
    page.goto(f"{SITE}/investigate")
    expect(page.get_by_role("heading", name="Not open yet")).to_be_visible()
