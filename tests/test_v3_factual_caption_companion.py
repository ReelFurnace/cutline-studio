"""Private warm companion WSGI probe. Does not qualify normal app or cold auth."""
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from cutline.v3.api import V3API
from cutline.v3.assets import AssetStore
from cutline.v3.director_execution import DirectorExecution
from cutline.v3.review_service import ReviewService
from cutline.v3.store import V3Store
from factual_caption_companion_fixture import make_companion
import test_v3_director_execution as bridge
import test_v3_factual_diagnostics as native

_JS = Path(__file__).with_name("factual-caption-companion.cjs")
_DATA = "/api/v3/__fixture/private-caption"
_PAGE = "/__fixture/review-caption"
_CLOCK = re.compile(rb"(?m)^(\d{2}:\d{2}:\d{2}\.\d{3}) --> (\d{2}:\d{2}:\d{2}\.\d{3})$")
_SENTENCE = native._TEXT.encode()


def _ms(value):
    h, m, s, ms = map(int, value.replace(b".", b":").split(b":"))
    return h * 3600000 + m * 60000 + s * 1000 + ms


@unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "prlimit")), "Native fixture tools")
class WarmFactualReviewCompanionTests(bridge.BridgeFixture, unittest.TestCase):
    setUp = native.FactualDiagnosticReadTests.setUp
    _arrange = native.FactualDiagnosticReadTests._arrange
    _rows = staticmethod(native.FactualDiagnosticReadTests._rows)

    def test_owner_default_companion_projects_only_real_retained_timing_and_no_domain_writes(self):
        run, session = self._arrange("companion-owner")
        other, _ = self._arrange("companion-other", finished=False)
        # Native owner catalog registration is an explicit fixture write before freezing requests.
        other_workspace = self.studio.tenants.workspaces(None).create("Companion different workspace")
        cookie = "reelfurnace-workspace=" + other_workspace
        self.assertEqual(self.studio.tenants.workspaces(None).active(cookie), other_workspace)
        app = make_companion(self.studio, self.capability, self.reader, self.bridge, run=run, session=session,
                             claims=(native._CLAIM, native._WRONG_CUT), javascript=_JS.read_bytes())
        actual = self.reader.session(run, session)
        record = actual["binding"]["artifacts"]["_captions"]
        sealed = self.reader.assets.get(record["revision_id"])
        caption_path = self.reader.assets.path(sealed, verify=True)
        raw = caption_path.read_bytes()
        # Independent observation of exact retained VTT clock; text is never parsed from
        # an unverified source link nor transformed into a factual approval.
        expected_clock, = [tuple(map(_ms, _CLOCK.search(cue).groups()))
                           for cue in raw.split(b"\n\n")
                           if re.sub(rb"\s+", b" ", cue).endswith(_SENTENCE)]
        base = self._rows(self.reader)
        keys = {"run": run, "session": session, "claim": native._CLAIM}
        legacy_tx = self.legacy.tx

        def read_only(write=True, *args, **kwargs):
            if write is not False:
                raise AssertionError("The enrolled companion must never begin a domain write.")
            return legacy_tx(False, *args, **kwargs)

        def wsgi(path=_DATA, *, query=None, act=None, credential=None, method="GET", workspace="default"):
            e = {"PATH_INFO": path, "REQUEST_METHOD": method, "QUERY_STRING": urlencode(query or {}),
                 "HTTP_COOKIE": act or "", "HTTP_AUTHORIZATION": self.auth if credential is None else credential,
                 "HTTP_X_CUTLINE_WORKSPACE": workspace, "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default",
                 "wsgi.input": BytesIO(), "CONTENT_LENGTH": "0", "HTTP_HOST": "localhost", "wsgi.url_scheme": "http"}
            output = []
            raw_body = b"".join(app(e, lambda status, fields: output.extend((status, dict(fields)))))
            return int(output[0].split()[0]), output[1], raw_body

        def read_held(query=None, **kwargs):
            status, _, body = wsgi(query=keys if query is None else query, **kwargs)
            if status == 200:
                self.assertEqual(json.loads(body)["observation"], "unavailable")
            self.assertNotIn(b"range_ms", body)
            self.assertNotIn(_SENTENCE, body)
            return status

        def no_reopen(*args, **kwargs):
            raise AssertionError("No constructors, legacy path readers, or prior route entered.")
        with (patch.object(self.legacy, "tx", side_effect=read_only),
              patch.object(self.reader, "_current", side_effect=no_reopen),
              patch.object(self.reader.assets, "path", side_effect=no_reopen),
              patch.object(V3API, "__init__", side_effect=no_reopen),
              patch.object(V3Store, "__init__", side_effect=no_reopen),
              patch.object(DirectorExecution, "__init__", side_effect=no_reopen),
              patch.object(ReviewService, "__init__", side_effect=no_reopen),
              patch.object(AssetStore, "__init__", side_effect=no_reopen)):
            code, headers, body = wsgi(query=keys)
            self.assertEqual(code, 200)
            self.assertEqual(headers["Cache-Control"], "private, no-store")
            self.assertEqual(headers["X-Cutline-Review-Scope"], "owner/default")
            self.assertEqual(json.loads(body), {
                "version": 1, "scope": "owner/default", "observation": "saved_caption_match",
                "range_ms": list(expected_clock), "source": "not_assessed", "spoken": "not_assessed",
                "on_screen": "not_assessed", "independent_review_required": True})
            self.assertNotIn(_SENTENCE, body)
            self.assertNotIn(record["sha256"].encode(), body)
            self.assertNotIn(b"https:", body)
            self.assertEqual(read_held(credential=""), 404)
            self.assertEqual(read_held(act=cookie), 404)
            self.assertEqual(read_held(workspace=other_workspace), 404)
            self.assertEqual(read_held(method="POST"), 405)
            self.assertEqual(read_held({**keys, "source": "caller-supplied"}), 404)
            self.assertEqual(read_held({**keys, "claim": native._WRONG_CUT}), 200)
            self.assertEqual(read_held({**keys, "run": other}), 200)
            with patch.object(self.reader, "clock", return_value=actual["expires_at"]):
                self.assertEqual(read_held(), 200)
            try:
                caption_path.write_bytes(b"!" + raw[1:])  # Explicit controlled tamper by the fixture only.
                self.assertEqual(read_held(), 200)
            finally:
                caption_path.write_bytes(raw)
            self.assertEqual(wsgi(query=keys)[2], body)
            self.assertEqual(wsgi(_DATA + "-scope")[0], 200)
            self.assertEqual(wsgi(_DATA + "-scope", act=cookie)[0], 404)
            self.assertEqual(wsgi(_PAGE)[0], 200)
            self.assertEqual(wsgi(_PAGE, act=cookie)[0], 404)
            self.assertNotIn(_SENTENCE, wsgi(_PAGE)[2])
            self.assertEqual(self._rows(self.reader), base)
