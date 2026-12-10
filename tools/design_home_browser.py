"""Opt-in browser check for Projection Room's public motion and floating controls.

Requires a local Chromium + Python Playwright. Serves real Studio responses in
process. No network listener, authentication, private workspace or provider.
"""
import argparse
import io
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cutline.db import Store
from cutline.server import Studio

HOST = "cutline-layout.invalid"
ASSETS = {"/", "/home.css", "/controls.css", "/home.js", "/home-mark.svg"}


def check(browser, studio, width):
    blocked, errors = [], []
    page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="no-preference")

    def local_only(route):
        request = route.request
        where = urlsplit(request.url)
        if (where.scheme, where.hostname, request.method) != ("https", HOST, "GET") or where.path not in ASSETS:
            blocked.append((request.method, where.path))
            route.abort()
            return
        meta = []
        body = b"".join(studio({"PATH_INFO": where.path, "QUERY_STRING": "", "REQUEST_METHOD": "GET",
                                "wsgi.input": io.BytesIO(b"")},
                               lambda status, headers: meta.extend([int(status[:3]), dict(headers)])))
        assert meta[0] == 200, (where.path, meta[0])
        route.fulfill(status=meta[0], headers=meta[1], body=body)

    try:
        page.route("**/*", local_only)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_default_timeout(6000)
        page.goto("https://" + HOST, wait_until="networkidle")
        pause = page.get_by_role("button", name="Pause animation")
        pause.click()
        page.get_by_role("button", name="Play animation").click()
        mascot = page.locator("#mascot-toggle")
        mascot.click()
        page.reload(wait_until="networkidle")
        assert mascot.get_attribute("aria-pressed") == "false"
        mascot.click()
        assert mascot.get_attribute("aria-pressed") == "true"
        page.emulate_media(reduced_motion="reduce")
        page.locator("#pause-embers").wait_for(state="hidden")
        page.reload(wait_until="networkidle")
        page.locator("#pause-embers").wait_for(state="hidden")
        page.evaluate("window.scrollTo(0, 1200)")
        # Use a real pointer click, not JavaScript click/force: the mascot must not intercept it.
        page.get_by_role("link", name="Back to top").click()
        page.wait_for_function("window.scrollY < 12 && document.activeElement.id === 'top'")
        assert not errors and not blocked, (errors, blocked)
    finally:
        page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", help="Optional path to an existing Chromium executable")
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright
    with TemporaryDirectory() as directory, patch.dict(os.environ, {"CUTLINE_PUBLIC_SIGNUP": "1"}, clear=True):
        studio = Studio(Store(directory), None)
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=args.chromium, headless=True)
            try:
                for width in (320, 390, 1440):
                    check(browser, studio, width)
                    print(f"{width}px: motion, persisted mascot, real return-to-top click and focus passed")
            finally:
                browser.close()


if __name__ == "__main__":
    main()
