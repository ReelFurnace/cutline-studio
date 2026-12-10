"""Checked static build and real authenticated WSGI route boundaries.

The synthetic bytes below isolate filesystem and routing rejection behavior.
Actual Vite output is required by frontend_preflight in the build/image jobs.
Neither suite is a browser or creative-video acceptance test.
"""
import copy
from html.parser import HTMLParser
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import server
from cutline.frontend_assets import BuildUnavailable, ENTRY, InspectorBuild, PREFIX
import test_v3_director_journal as fixture


SCRIPT = "assets/plan-inspector-abcdefgh.js"
STYLE = "assets/plan-inspector-ijklmnop.css"
MANIFEST = {ENTRY: {"file": SCRIPT, "name": "main", "src": ENTRY, "isEntry": True, "css": [STYLE]}}


def create_build(root):
    (root / "assets").mkdir(parents=True)
    (root / ".vite").mkdir()
    (root / ".vite/manifest.json").write_text(json.dumps(MANIFEST))
    (root / SCRIPT).write_bytes(b"console.info('isolated route fixture');")
    (root / STYLE).write_bytes(b".fixture { color: inherit; }")


class InspectorAssetBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "build"
        create_build(self.root)

    def test_only_fixed_outputs_are_included_and_exposed(self):
        (self.root / "assets/ignored.js").write_text("unlisted")
        build = InspectorBuild.open(self.root)
        self.assertEqual(build.asset(PREFIX + SCRIPT), ((self.root / SCRIPT).read_bytes(), "text/javascript; charset=utf-8"))
        self.assertEqual(build.asset(PREFIX + STYLE), ((self.root / STYLE).read_bytes(), "text/css; charset=utf-8"))
        for path in ("/assets/ignored.js", PREFIX + "assets/ignored.js", PREFIX + "../assets/" + SCRIPT,
                     PREFIX + SCRIPT + "?injected=1", PREFIX + ".vite/manifest.json"):
            self.assertIsNone(build.asset(path))

    def test_manifest_requires_exact_known_schema_and_local_paths(self):
        candidates = [None, [], {}, {**MANIFEST, "unknown.ts": {}}, {ENTRY: "not an entry"}]
        for key, value in (("file", "https://example.invalid/code.js"), ("file", "/absolute.js"),
                           ("file", "assets/../escape.js"), ("file", "assets\\escape.js"),
                           ("file", SCRIPT + "?query=1"), ("file", SCRIPT + "\x00"),
                           ("file", "assets/plan-inspector-aa.js"), ("isEntry", 1),
                           ("src", "src/other.tsx"), ("name", "other"), ("css", []),
                           ("css", [STYLE, STYLE]), ("css", ["https://example.invalid/a.css"]),
                           ("imports", ["external.js"]), ("dynamicImports", [])):
            changed = copy.deepcopy(MANIFEST)
            changed[ENTRY][key] = value
            candidates.append(changed)
        for manifest in candidates:
            with self.subTest(manifest=manifest):
                (self.root / ".vite/manifest.json").write_text(json.dumps(manifest))
                with self.assertRaises(BuildUnavailable):
                    InspectorBuild.open(self.root)

    def test_duplicate_keys_invalid_unicode_and_bounded_reads_hold(self):
        valid = json.dumps(MANIFEST)
        invalid = [b"\xff", b"{" * 2000, b" " * 16385,
                   (valid[:-1] + ',"src/main.tsx":{}}').encode(), b'{"src/main.tsx":NaN}']
        for raw in invalid:
            with self.subTest(raw=raw[:20]):
                (self.root / ".vite/manifest.json").write_bytes(raw)
                with self.assertRaises(BuildUnavailable):
                    InspectorBuild.open(self.root)
        (self.root / ".vite/manifest.json").write_text(valid)
        (self.root / SCRIPT).write_bytes(b"x" * (1024 * 1024 + 1))
        with self.assertRaises(BuildUnavailable):
            InspectorBuild.open(self.root)

    def test_linked_directories_files_hardlinks_and_fifo_are_rejected(self):
        original = (self.root / SCRIPT).read_bytes()
        outside = Path(self.temporary.name) / "outside.js"
        outside.write_bytes(original)
        (self.root / SCRIPT).unlink()
        (self.root / SCRIPT).symlink_to(outside)
        with self.assertRaises(BuildUnavailable):
            InspectorBuild.open(self.root)
        (self.root / SCRIPT).unlink()
        os.link(outside, self.root / SCRIPT)
        with self.assertRaises(BuildUnavailable):
            InspectorBuild.open(self.root)
        (self.root / SCRIPT).unlink()
        os.mkfifo(self.root / SCRIPT)
        with self.assertRaises(BuildUnavailable):
            InspectorBuild.open(self.root)
        (self.root / SCRIPT).unlink()
        (self.root / SCRIPT).write_bytes(original)
        (self.root / "assets").rename(self.root / "asset-originals")
        (self.root / "assets").symlink_to(self.root / "asset-originals", target_is_directory=True)
        with self.assertRaises(BuildUnavailable):
            InspectorBuild.open(self.root)
        alias = Path(self.temporary.name) / "linked-build"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(BuildUnavailable):
            InspectorBuild.open(alias)


class InspectorWSGITests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.DirectorJournalTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.web = Path(self.fixture.temp.name) / "web"
        self.web.mkdir()
        for name in ("plan-inspector.html", "director.html", "review.html", "shell.css", "shell.js"):
            shutil.copyfile(server.WEB / name, self.web / name)
        create_build(self.web / "plan-inspector-build")
        patched = patch.object(server, "WEB", self.web)
        patched.start()
        self.addCleanup(patched.stop)

    def request(self, path, *, method="GET", authenticated=True, query="", headers=None):
        environ = {"PATH_INFO": path, "REQUEST_METHOD": method, "QUERY_STRING": query,
                   "HTTP_AUTHORIZATION": self.fixture.auth if authenticated else "",
                   "HTTP_COOKIE": "", "HTTP_HOST": "localhost", "wsgi.url_scheme": "http",
                   "wsgi.input": BytesIO(), "CONTENT_LENGTH": "0"}
        environ.update(headers or {})
        meta = []
        result = self.fixture.studio(environ, lambda status, fields: meta.extend((int(status.split()[0]), dict(fields))))
        try:
            body = b"".join(result)
        finally:
            close = getattr(result, "close", None)
            if close:
                close()
        return meta[0], meta[1], body

    def test_shell_assets_head_and_existing_page_preserve_private_authenticated_contract(self):
        before = self.fixture.counts()
        status, headers, page = self.request("/plan-inspector")
        self.assertEqual(status, 200)
        self.assertIn(b'<meta name="inspector-account" content="owner">', page)
        self.assertIn(b'<meta name="inspector-scope" content="default">', page)
        self.assertIn(b'id="plan-inspector-root"', page)
        self.assertNotIn(b"director.js", page)
        self.assertIn((PREFIX + SCRIPT).encode(), page)
        for path, content_type in (("/plan-inspector", "text/html; charset=utf-8"),
                                   (PREFIX + SCRIPT, "text/javascript; charset=utf-8"),
                                   (PREFIX + STYLE, "text/css; charset=utf-8")):
            status, headers, payload = self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], content_type)
            self.assertEqual(headers["Cache-Control"], "private, no-store")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
            head_status, head_headers, head = self.request(path, method="HEAD")
            self.assertEqual((head_status, head, int(head_headers["Content-Length"])), (200, b"", len(payload)))
            self.assertEqual(self.request(path, authenticated=False)[0], 401)
        self.assertIn(b"/director.js", self.request("/director")[2])
        self.assertEqual(self.fixture.counts(), before)

    def test_review_family_uses_studio_rail_on_real_index_and_deep_links(self):
        class Structure(HTMLParser):
            def __init__(self, page):
                super().__init__()
                self.tags = []
                self.feed(page.decode())

            def handle_starttag(self, tag, attrs):
                self.tags.append((tag, dict(attrs)))

            def select(self, tag, **attrs):
                return [a for name, a in self.tags if name == tag
                        and all(a.get(k) == v for k, v in attrs.items())]

        fixture_id = "00000000-0000-4000-a000-000000000001"
        director_id = "director_job_" + "1" * 32
        self.fixture.studio.v3_review_ui_enabled = True
        before = self.fixture.counts()
        core = {"/create", "/runs", "/library", "/publishing", "/settings"}
        for index, suffix, main, frontend in (
            ("/director", director_id, "director-main", "/director.js"),
            ("/reviews", fixture_id, "review-main", "/review.js"),
            ("/plan-inspector", director_id, "inspector-main", PREFIX + SCRIPT),
        ):
            for path in (index, index + "/" + suffix):
                with self.subTest(path=path):
                    status, headers, page = self.request(path)
                    self.assertEqual(status, 200)
                    self.assertEqual(headers["Cache-Control"], "private, no-store")
                    self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
                    doc = Structure(page)
                    self.assertIn("studio-shell", doc.select("body")[0]["class"].split())
                    self.assertEqual(len(doc.select("main", id=main)), 1)
                    self.assertEqual(len(doc.select("aside", id="studio-sidebar")), 1)
                    toggle, = doc.select("button", id="sidebar-collapse")
                    self.assertEqual(toggle["aria-controls"], "studio-sidebar")
                    current, = doc.select("a", **{"aria-current": "page"})
                    self.assertEqual(current["href"], index)
                    self.assertTrue(current["aria-label"])
                    self.assertTrue(core.issubset({link.get("href") for link in doc.select("a")}))
                    self.assertTrue(doc.select("a", href="#" + main))
                    self.assertEqual(len(doc.select("script", src="/shell.js")), 1)
                    self.assertEqual(len(doc.select("script", src=frontend)), 1)
                    sheets = [a["href"] for a in doc.select("link", rel="stylesheet")]
                    self.assertEqual(sheets.count("/shell.css"), 1)
                    self.assertEqual(sheets[-1], "/controls.css")
                    self.assertEqual(self.request(path, authenticated=False)[0], 401)
                    code, _, stale = self.request(path, query="workspace_scope=other")
                    self.assertEqual(code, 409)
                    self.assertEqual(json.loads(stale)["code"], "WORKSPACE_CHANGED")
        self.assertEqual(self.request("/shell.js", authenticated=False)[0], 401)
        self.assertEqual(self.request("/shell.css", authenticated=False)[0], 401)
        self.assertEqual(self.request("/shell.js")[0], 200)
        self.assertEqual(self.request("/shell.css")[0], 200)
        self.assertEqual(self.fixture.counts(), before)

    def test_scope_mismatch_unknown_query_and_unlisted_assets_hold(self):
        for query in ("review_scope=other%2Fdefault", "workspace_scope=other", "workspace_scope=default&workspace_scope=default"):
            self.assertEqual(self.request("/plan-inspector", query=query)[0], 409)
        self.assertEqual(self.request("/plan-inspector", headers={"HTTP_X_CUTLINE_REVIEW_SCOPE": "other/default"})[0], 409)
        self.assertEqual(self.request("/plan-inspector", query="source=https%3A%2F%2Fexample.invalid")[0], 400)
        for path in ("../plan-inspector.html", ".vite/manifest.json", "assets/plan-inspector-unknown000.js",
                     "assets/%2e%2e/plan-inspector.html", "assets//plan-inspector-abcdefgh.js"):
            self.assertEqual(self.request(PREFIX + path)[0], 404)

    def test_missing_or_incompatible_build_holds_only_pilot_and_feature_flag_is_required(self):
        manifest = self.web / "plan-inspector-build/.vite/manifest.json"
        manifest.unlink()
        self.assertEqual(self.request("/plan-inspector")[0], 503)
        self.assertEqual(self.request(PREFIX + SCRIPT)[0], 503)
        self.assertEqual(self.request("/director")[0], 200)
        manifest.write_text(json.dumps({ENTRY: {**MANIFEST[ENTRY], "imports": ["unknown"]}}))
        self.assertEqual(self.request("/plan-inspector")[0], 503)
        self.fixture.studio.v3_director_journal_enabled = False
        self.assertEqual(self.request("/plan-inspector")[0], 404)
        self.assertEqual(self.request(PREFIX + SCRIPT)[0], 404)


if __name__ == "__main__":
    unittest.main()
