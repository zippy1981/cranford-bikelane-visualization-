"""Drives the real page in Chromium. Skipped when no browser is installed (`uv run playwright install chromium`)."""

import os
import threading

import pytest
from playwright.sync_api import Error, sync_playwright
from werkzeug.serving import make_server

from app.server import create_app


@pytest.fixture
def page(store):
    http = make_server("127.0.0.1", 0, create_app(store).server, threaded=True)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=os.environ.get("BIKEMAP_CHROMIUM") or None)
        except Error as exc:
            http.shutdown()
            if os.environ.get("CI"):
                raise
            pytest.skip(f"no browser: {str(exc).splitlines()[0]}")
        page = browser.new_page(viewport={"width": 1300, "height": 900})
        page.route("**/basemap/**", lambda r: r.abort())  # no calls to NJGIS from tests
        page.problems = []
        page.on("pageerror", lambda e: page.problems.append(str(e)))
        page.goto(f"http://127.0.0.1:{http.server_port}/")
        page.wait_for_function(
            "document.querySelectorAll('path.leaflet-interactive').length > 3000", timeout=30000
        )
        yield page
        assert page.problems == []
        browser.close()
    http.shutdown()


def test_vote_and_comment(page, store):
    page.get_by_text("Proposals", exact=True).click()
    card = page.locator("details.proposal", has_text="Broadway")
    card.locator("summary").click()
    card.get_by_role("button", name="Support").click()
    card.get_by_text("You support this.").wait_for()
    assert "1 support, 0 oppose" in card.inner_text()
    card.get_by_role("button", name="Oppose").click()
    card.get_by_text("0 support, 1 oppose").wait_for()

    card.locator("textarea").fill("Call me at 908-555-0100")
    card.get_by_role("button", name="Send comment").click()
    card.get_by_text("a phone number").wait_for()
    assert card.locator("textarea").input_value()  # the text is kept so it can be fixed
    card.locator("textarea").fill("<b>Good</b> link to the shops")
    card.get_by_role("button", name="Send comment").click()
    card.get_by_text("once it has been reviewed").wait_for()

    store.moderate(store.comments("pending")[0]["id"], "approved")
    page.reload()
    page.get_by_text("Proposals", exact=True).click()
    card.locator("summary").click()
    card.get_by_text("<b>Good</b> link to the shops").wait_for()  # shown as text, not as HTML
    assert "0 support, 1 oppose" in card.inner_text()  # the vote survived the reload
    assert "on" in card.get_by_role("button", name="Oppose").get_attribute("class").split()


def test_route_popup_leads_to_its_proposal(page):
    route = page.locator("path[stroke='#257de0']").first
    route.dispatch_event("click")
    popup = page.locator(".leaflet-popup-content")
    popup.wait_for()
    text = popup.inner_text()
    assert "of 32" in text and "County" in text and "OpenStreetMap" in text
    popup.get_by_role("button", name="Vote or comment").click()
    page.locator("details.proposal[open]").wait_for()


def test_layer_toggles_and_highlight(page):
    streets = "path.leaflet-interactive"
    page.get_by_label("Streets", exact=True).uncheck()
    page.wait_for_function(f"document.querySelectorAll('{streets}').length < 1500")
    page.get_by_label("Streets", exact=True).check()
    page.wait_for_function(f"document.querySelectorAll('{streets}').length > 3000")
    page.get_by_label("Schools", exact=True).check()
    page.wait_for_selector("img[src*='school'], .leaflet-marker-icon")
    page.get_by_label("Locust Street").check()
    page.wait_for_timeout(1500)
    assert page.locator("path[stroke='#000000'], path[stroke='#000']").count() > 0
