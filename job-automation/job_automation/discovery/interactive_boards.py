"""Interactive job board presets & human-assisted browser capture (LinkedIn, Wellfound, YC, Naukri)."""

from __future__ import annotations

from typing import Any


def list_interactive_boards(cfg: dict[str, Any]) -> list[dict[str, str]]:
    """Return pre-filtered remote AI/Backend search presets for authenticated boards."""
    boards = cfg.get("interactive_boards", {})
    out: list[dict[str, str]] = []
    for key, info in boards.items():
        out.append(
            {
                "board_id": key,
                "name": info.get("name", key),
                "search_url": info.get("search_url", ""),
                "note": "Requires your own signed-in browser session; never bypasses CAPTCHAs or bot checks.",
            }
        )
    return out


def launch_interactive_board_capture(search_url: str) -> dict[str, Any]:
    """Open an interactive visible Playwright Chromium tab so the user can sign in & capture a JD cleanly."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return {
            "status": "playwright_not_installed",
            "search_url": search_url,
            "instructions": (
                "Install Playwright (`pip install playwright && playwright install chromium`) to launch "
                "assisted browser capture, OR open the search_url directly in your browser and paste promising "
                "job URLs / descriptions into the Manual Job Queue in the dashboard."
            ),
        }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
        return {
            "status": "opened_for_human_browsing",
            "search_url": search_url,
            "page_title": page.title(),
            "instructions": "Sign in if prompted, filter roles, and copy JD URLs into Manual Intake or the Dashboard.",
        }
