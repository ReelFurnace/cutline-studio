"""Offline checks for the shared frontend contract; these do not inspect a rendered browser."""
import io
import os
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SHEET = "/controls.css"


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.modes, self.sheets, self.mains, self.skips = [], [], [], []
        self.titles = 0
        self.feed(html)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "html":
            self.modes.append(attrs.get("data-rf-mode"))
        elif tag == "link" and "stylesheet" in attrs.get("rel", "").split():
            self.sheets.append(attrs.get("href"))
        elif tag == "main":
            self.mains.append(attrs.get("id"))
        elif tag == "a" and "skip" in attrs.get("class", "").split():
            self.skips.append(attrs.get("href"))
        elif tag == "h1":
            self.titles += 1


def luminance(hex_value):
    rgb = (int(hex_value[i:i + 2], 16) / 255 for i in (1, 3, 5))
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    return sum(w * v for w, v in zip((.2126, .7152, .0722), linear))


def palette(source):
    values = dict(re.findall(r"--rf-([a-z-]+):\s*(#[0-9a-f]{6}|var\(--rf-[a-z-]+\))\s*;", source))

    def color(key):
        value = values[key]
        if value.startswith("var"):
            return color(value[len("var(--rf-"):-1])
        return luminance(value)
    return color


class DesignContractTests(unittest.TestCase):
    def test_each_template_declares_mode_sheet_and_working_skip(self):
        modes = {
            "public": "home", "read": "privacy terms", "access": "sign-in public-sign-in onboarding",
            "operate": "index director run runs plan-inspector publishing review settings library library-review",
        }
        expected = {stem: mode for mode, stems in modes.items() for stem in stems.split()}
        self.assertEqual({p.stem for p in WEB.glob("*.html")}, set(expected),
                         "Classify new pages in the design contract")
        for name, mode in expected.items():
            with self.subTest(template=name):
                page = Page((WEB / (name + ".html")).read_text())
                self.assertEqual(page.modes, [mode])
                self.assertEqual(page.sheets.count(SHEET), 1)
                self.assertEqual(page.sheets[-1], SHEET)
                self.assertEqual(len(page.mains), 1)
                self.assertEqual(page.skips, ["#" + page.mains[0]])
                self.assertEqual(page.titles, 1)

    def test_theme_pairs_meet_design_minimums(self):
        source = (WEB / SHEET[1:]).read_text()
        dark = source.split(":root[data-rf-mode] {", 1)[1].split("}", 1)[0]
        light = source.split(':root:is([data-rf-mode="public"], [data-rf-mode="read"]) {', 1)[1].split("}", 1)[0]
        for mode, section in (("operate / access", dark), ("public / read", dark + light)):
            color = palette(section)
            pairs = [(text, surface, 4.5)
                     for surface in ("canvas", "surface", "raised", "field")
                     for text in ("ink", "muted", "ember", "danger", "success", "warning")]
            pairs.extend([("on-ember", "ember", 4.5), ("print", "paper", 4.5)])
            pairs.extend([(edge, surface, 3) for surface in ("canvas", "surface", "raised", "field")
                          for edge in ("focus", "edge")])
            for fg, bg, minimum in pairs:
                with self.subTest(theme=mode, foreground=fg, background=bg):
                    lower, higher = sorted((color(fg), color(bg)))
                    self.assertGreaterEqual((higher + .05) / (lower + .05), minimum)

    def test_public_sheet_does_not_grant_access_to_private_routes(self):
        for is_public in (False, True):
            with self.subTest(public=is_public), TemporaryDirectory() as temp:
                with patch.dict(os.environ, {"CUTLINE_PUBLIC_SIGNUP": str(int(is_public))}, clear=True):
                    app = Studio(Store(temp), "offline-owner-password")

                    def read(path, method="GET"):
                        meta = []
                        body = b"".join(app({"PATH_INFO": path, "QUERY_STRING": "", "REQUEST_METHOD": method,
                                             "wsgi.input": io.BytesIO(b"")},
                                            lambda status, headers: meta.extend([status[:3], dict(headers)])))
                        return (*meta, body)

                    status, headers, css = read(SHEET)
                    self.assertEqual((status, headers["Content-Type"]), ("200", "text/css; charset=utf-8"))
                    self.assertEqual(css, (WEB / SHEET[1:]).read_bytes())
                    status, headers, body = read(SHEET, "HEAD")
                    self.assertEqual((status, headers["Content-Length"], body), ("200", str(len(css)), b""))
                    self.assertEqual(read("/api/runs")[0], "401")
                    status, _, signin = read("/sign-in")
                    self.assertEqual(status, "200")
                    self.assertEqual(Page(signin.decode()).modes, ["access"])
                    if is_public:
                        landing = read("/")[2]
                        self.assertIn(b'href="/sign-up"', landing)
                        self.assertIn(b'Public beta</span>', landing)
                        self.assertNotIn(b'data-legacy-open', landing)
                        self.assertIn(b'Create your account', read("/sign-up")[2])
                    else:
                        self.assertEqual(read("/sign-up")[1]["Location"], "/sign-in")
                        self.assertEqual(read("/studio.js")[0], "401")
                        self.assertNotIn(b'Create your account', signin)


if __name__ == "__main__":
    unittest.main()
