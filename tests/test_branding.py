import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path


class BrandTags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.icons = []
        self.logos = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "link" and attrs.get("rel") == "icon":
            self.icons.append(attrs.get("href"))
        if tag == "img" and attrs.get("src") == "/home-mark.svg":
            self.logos.append(attrs)


class Branding(unittest.TestCase):
    web = Path(__file__).resolve().parents[1] / "web"

    def test_all_pages_share_the_reelfurnace_mark(self):
        for page in sorted(self.web.glob("*.html")):
            with self.subTest(page=page.name):
                html = page.read_text()
                self.assertIn("ReelFurnace", html)
                self.assertNotIn("Cutline Studio", html)
                tags = BrandTags()
                tags.feed(html)
                self.assertEqual(tags.icons, ["/home-mark.svg"])
                self.assertTrue(tags.logos)
                for img in tags.logos:
                    self.assertEqual(img["alt"], "")
                    self.assertEqual(img["width"], img["height"])

    def test_favicon_is_scalable_and_privacy_has_contact(self):
        svg = ET.parse(self.web / "home-mark.svg").getroot()
        self.assertEqual(svg.get("viewBox"), "0 0 64 64")
        self.assertIn('href="mailto:reelfurnace@gmail.com"', (self.web / "privacy.html").read_text())
