import functools
import http.server
import json
import os
import re
import socket
import threading
import time
from urllib.parse import urlsplit
import pytest
from playwright.sync_api import sync_playwright

DOCS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "docs"))
DEFAULT_PORT = 4173


def detect_base_path() -> str:
    """Read the Astro base path baked into docs/index.html (e.g. '/automatic-jav/' or '/')."""
    index_path = os.path.join(DOCS_DIR, "index.html")
    try:
        with open(index_path, "r", encoding="utf-8") as f:
            match = re.search(r'data-base="([^"]*)"', f.read(8192))
        if match and match.group(1):
            base = match.group(1)
            if not base.startswith("/"):
                base = "/" + base
            if not base.endswith("/"):
                base = base + "/"
            return base
    except OSError:
        pass
    return "/"


def has_json_items(filename: str) -> bool:
    path = os.path.join(DOCS_DIR, filename)
    if not os.path.exists(path):
        return False
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    items = data if isinstance(data, list) else data.get("items", [])
    return len(items) > 0


def is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    base_path = "/"

    def send_head(self):
        split = urlsplit(self.path)
        req_path = split.path
        prefix = self.base_path.rstrip("/")
        if prefix:
            if req_path == prefix:
                self.send_response(301)
                self.send_header("Location", prefix + "/")
                self.end_headers()
                return None
            if not req_path.startswith(prefix + "/"):
                self.send_error(404, "Not Found")
                return None
            stripped = req_path[len(prefix):] or "/"
            self.path = stripped + (f"?{split.query}" if split.query else "")
        return super().send_head()

    def log_message(self, format, *args):
        pass  # suppress request log spam in test output


@pytest.fixture(scope="session")
def server_url():
    port = DEFAULT_PORT
    server = None
    thread = None
    base_path = detect_base_path()

    if not is_port_open(port):
        handler = functools.partial(QuietHandler, directory=DOCS_DIR)
        QuietHandler.base_path = base_path
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        time.sleep(0.3)

    base_url = f"http://127.0.0.1:{port}{base_path.rstrip('/')}"
    yield base_url

    if server:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="session")
def browser_instance():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield browser
        browser.close()


def test_overview_page_desktop(server_url, browser_instance):
    context = browser_instance.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.goto(f"{server_url}/index.html")
    page.wait_for_load_state("networkidle")

    # Verify title & brand
    assert "JAV.guru" in page.title()
    assert page.get_by_role("banner").is_visible()

    # Home is a recent-post feed with entries from every source.
    assert page.get_by_role("heading", name="Latest posts.").is_visible()
    assert page.locator(".source-feed").count() == 6
    assert page.locator(".post-card").count() == 36
    for source in ["jav.guru", "missav", "onejav", "javct", "javenglish", "javhd"]:
        cards = page.locator(f'.post-card[data-source="{source}"]')
        assert cards.count() == 6
        dates = cards.evaluate_all("(cards) => cards.map(card => card.dataset.date)")
        assert dates == sorted(dates, reverse=True)
    missav_image = page.locator('.post-card[data-source="missav"] img').first.get_attribute("src")
    assert missav_image.startswith("https://")
    assert "imgproxy.mrspidyxd.workers.dev" not in missav_image

    # Statistics stay on their own route.
    assert page.locator('a[href$="stats.html"]').count() >= 1

    # Verify Command Palette keyboard shortcut
    page.keyboard.press("Meta+K")
    page.wait_for_timeout(300)
    cmd_dialog = page.locator("#cmd-dialog")
    assert cmd_dialog.is_visible()
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    assert not cmd_dialog.is_visible()

    # Test Theme Toggle
    theme_btn = page.locator("#theme-toggle-btn")
    theme_btn.click()
    page.wait_for_timeout(200)
    assert page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "light"
    theme_btn.click()
    page.wait_for_timeout(200)
    assert page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "dark"

    context.close()


def test_navigation_and_directory_aliases(server_url, browser_instance):
    context = browser_instance.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    # Test both .html and directory / variants
    for path in ["/browse.html", "/browse/", "/sitemap.html", "/sitemap/"]:
        res = page.goto(f"{server_url}{path}")
        assert res.status == 200, f"Failed to load {path}, got status {res.status}"
        assert page.locator("header").is_visible()

    context.close()


def test_browse_catalogue_and_player(server_url, browser_instance):
    context = browser_instance.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.goto(f"{server_url}/browse.html")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(1000)

    # Verify initial cards populated
    cards = page.locator("#cards-grid article")
    initial_count = cards.count()
    if initial_count == 0:
        if not has_json_items("catalogue.json"):
            context.close()
            pytest.skip("No cards loaded in browse grid (empty dataset)")
        pytest.fail("No cards loaded in browse grid despite non-empty catalogue.json")

    # Test Search Filter with an existing item code
    target_code = cards.first.locator(".card-code").first.text_content().strip()
    assert len(target_code) > 0, "First card has empty code"

    search_input = page.locator("#search-input")
    search_input.fill(target_code)
    page.wait_for_timeout(500)

    filtered_cards = page.locator("#cards-grid article")
    filtered_count = filtered_cards.count()
    assert 0 < filtered_count <= initial_count, f"Expected 0 < {filtered_count} <= {initial_count}"

    # Verify search results actually match the query
    for i in range(min(filtered_count, 3)):
        card_text = filtered_cards.nth(i).text_content()
        assert target_code.lower() in card_text.lower(), f"Card missing query '{target_code}': {card_text}"

    # Test Search Filter with a non-existent query (assert empty state)
    search_input.fill("xyz_nonexistent_query_99999")
    page.wait_for_timeout(500)
    assert page.locator("#cards-grid article").count() == 0
    assert "No matching records found" in page.locator("#cards-grid").text_content()

    # Clear search and assert restored count
    search_input.fill("")
    page.wait_for_timeout(500)
    assert page.locator("#cards-grid article").count() == initial_count

    # Open Video Player modal
    first_card = page.locator("#cards-grid article").first
    first_card.locator(".aspect-\\[16\\/10\\]").click()
    page.wait_for_timeout(500)
    player_dialog = page.locator("#video-player-dialog")
    assert player_dialog.is_visible()
    page.locator("#close-player-btn").click()
    page.wait_for_timeout(300)
    assert not player_dialog.is_visible()

    context.close()


def test_codes_page(server_url, browser_instance):
    context = browser_instance.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    bad_responses = []
    page.on("response", lambda r: bad_responses.append((r.status, r.url)) if r.url.startswith(server_url) and r.status >= 400 else None)
    page.goto(f"{server_url}/codes.html")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert not bad_responses, f"HTTP errors on codes page: {bad_responses}"
    chips = page.locator("#codes-grid button")
    assert chips.count() > 0, "No code chips loaded"
    assert "Failed to load" not in page.locator("#codes-grid").text_content()
    assert "<!doctype" not in chips.first.text_content().lower()
    context.close()


def test_models_page(server_url, browser_instance):
    context = browser_instance.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    bad_responses = []
    page.on("response", lambda r: bad_responses.append((r.status, r.url)) if r.url.startswith(server_url) and r.status >= 400 else None)
    page.goto(f"{server_url}/models.html")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert not bad_responses, f"HTTP errors on models page: {bad_responses}"
    models = page.locator("#models-grid a")
    if models.count() == 0:
        if not has_json_items("models.json"):
            context.close()
            pytest.skip("No models loaded (empty dataset)")
        pytest.fail("No models loaded despite non-empty models.json")
    context.close()


def test_stats_page(server_url, browser_instance):
    context = browser_instance.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    bad_responses = []
    page.on("response", lambda r: bad_responses.append((r.status, r.url)) if r.url.startswith(server_url) and r.status >= 400 else None)
    page.goto(f"{server_url}/stats.html")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert not bad_responses, f"HTTP errors on stats page: {bad_responses}"
    assert "historical dates recorded" in page.locator("#chart-total-days").text_content()
    bars = page.locator("#timeline-bars > div")
    assert bars.count() > 0, "No timeline bars rendered"
    context.close()


def test_sitemap_page(server_url, browser_instance):
    context = browser_instance.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    bad_responses = []
    page.on("response", lambda r: bad_responses.append((r.status, r.url)) if r.url.startswith(server_url) and r.status >= 400 else None)
    page.goto(f"{server_url}/sitemap.html")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    assert not bad_responses, f"HTTP errors on sitemap page: {bad_responses}"
    assert "indexed links" in page.locator("#sitemap-count").text_content()
    sitemap_rows = page.locator("#sitemap-list > div")
    assert sitemap_rows.count() > 0, "No sitemap rows rendered"
    context.close()


def test_mobile_responsiveness_and_overflow(server_url, browser_instance):
    context = browser_instance.new_context(viewport={"width": 375, "height": 667})
    page = context.new_page()
    page.goto(f"{server_url}/index.html")
    page.wait_for_load_state("networkidle")

    assert page.get_by_role("navigation", name="Main navigation").is_visible()
    scroll_width = page.evaluate("() => document.documentElement.scrollWidth")
    client_width = page.evaluate("() => document.documentElement.clientWidth")
    assert scroll_width <= client_width + 1, f"Horizontal overflow: {scroll_width} > {client_width}"
    context.close()


if __name__ == "__main__":
    pytest.main(["-v", __file__])
