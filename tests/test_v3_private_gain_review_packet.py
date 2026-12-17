"""Hosted authenticated WSGI gain packet from a genuinely completed private worker."""
import errno
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.server import Studio
from cutline.v3.execution import digest_json
from cutline.v3.private_gain_execution import private_gain_execution_handlers, reopen_private_gain_execution
from cutline.v3.private_gain_execution_revision import compile_private_gain_render_revision
from cutline.v3.private_gain_review_bundle import _PacketAssets, write_private_gain_review_packet
from cutline.v3.private_gain_revision import compile_private_gain_execution
from cutline.v3.private_gain_vault import enroll_private_gain_vault, existing_private_gain_assets
from cutline.v3.private_gain_worker import PrivateGainWorker
from cutline.v3.store import V3Store
from test_v3_private_gain_admission import _SCOPE, _parent


_ENDPOINT = "/api/v3/private-native-export"


def _call(studio, path, *, auth=True, workspace="default", method="GET", range_=None, consume=True):
    headers = {"PATH_INFO": path, "REQUEST_METHOD": method, "QUERY_STRING": "", "wsgi.input": BytesIO(),
               "CONTENT_LENGTH": "0", "HTTP_HOST": "localhost", "wsgi.url_scheme": "http",
               "HTTP_AUTHORIZATION": studio.credential if auth and studio.credential else "",
               "HTTP_COOKIE": "" if workspace == "default" else "reelfurnace-workspace=" + workspace,
               "HTTP_X_CUTLINE_WORKSPACE": workspace, "HTTP_X_CUTLINE_REVIEW_SCOPE": f"owner/{workspace}"}
    if range_:
        headers["HTTP_RANGE"] = range_
    meta = []
    reply = studio(headers, lambda status, fields: meta.extend((int(status.split()[0]), dict(fields))))
    if not consume:
        return (*meta, reply)
    try:
        return (*meta, b"".join(reply))
    finally:
        if hasattr(reply, "close"):
            reply.close()


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class GainReviewPacketHostedTests(unittest.TestCase):
    def test_real_owner_review_packet_exact_downloads_and_wrong_pin_is_rejected_before_media(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError(
                "No network in a gain Review packet")) as network:
            root = Path(name)
            legacy = Store(root / "gain-work", allow_legacy_key=False)
            producer = V3Store(legacy, _SCOPE, private_narrated_worker=True)
            parent, prior_verify, prior = _parent(root, producer)
            enroll_private_gain_vault(legacy)
            parked = V3Store(legacy, _SCOPE, initialize=False, private_gain_admission=True)
            basis = compile_private_gain_execution(parent_run_id=parent, parent_verify_attempt_id=prior_verify,
                parent_receipt_sha256=digest_json(prior), asset_store=existing_private_gain_assets(parked))
            parked_run = parked.create(basis, request_id="packet-parked")
            gain = V3Store(legacy, _SCOPE, initialize=False, private_gain_execution=True)
            revision = compile_private_gain_render_revision(parked_run, execution_store=gain)
            run = gain.create(revision, request_id="packet-actual")
            worker = PrivateGainWorker(gain, handlers=private_gain_execution_handlers())
            self.assertTrue(worker.tick(run))
            packet = root / "owner-gain-review"
            with self.assertRaises(Conflict):
                write_private_gain_review_packet(gain, run, str(uuid4()), packet)
            self.assertFalse(packet.exists())  # No successful Verify and nothing published even locally.
            self.assertTrue(worker.tick(run))
            receipt = reopen_private_gain_execution(gain, run)
            with self.assertRaises(Conflict):
                write_private_gain_review_packet(gain, run, prior_verify, packet)
            self.assertFalse(packet.exists())
            with self.assertRaises(Conflict):
                write_private_gain_review_packet(gain, run, receipt["attempt_id"], legacy.root / "not-an-app-packet")
            interrupted = root / "interrupted-gain-review"
            uncertain = root / "uncertain-gain-review"
            real_fsync = os.fsync

            def fail_actual_copy(fd):
                if os.readlink(f"/proc/self/fd/{fd}") == str(interrupted / "candidate.mp4"):
                    raise OSError(errno.EIO, "fixture interrupts the actual retained media copy")
                return real_fsync(fd)

            # Keep the real exporter, source verification and byte-copy
            # path. Interrupt its first payload fsync before manifest work.
            with patch("cutline.v3.private_gain_review_bundle.os.fsync", side_effect=fail_actual_copy):
                with self.assertRaises(OSError) as io_error:
                    write_private_gain_review_packet(gain, run, receipt["attempt_id"], interrupted)
            self.assertEqual(io_error.exception.errno, errno.EIO)
            self.assertTrue((interrupted / "candidate.mp4").is_file())
            self.assertFalse((interrupted / "manifest.json").exists())

            def fail_after_manifest(fd):
                if os.readlink(f"/proc/self/fd/{fd}") == str(uncertain):
                    self.assertTrue((uncertain / "manifest.json").is_file())
                    raise OSError(errno.EIO, "fixture interrupts final packet directory sync")
                return real_fsync(fd)

            with patch("cutline.v3.private_gain_review_bundle.os.fsync", side_effect=fail_after_manifest):
                with self.assertRaises(OSError) as late_error:
                    write_private_gain_review_packet(gain, run, receipt["attempt_id"], uncertain)
            self.assertEqual(late_error.exception.errno, errno.EIO)
            self.assertEqual({p.name for p in uncertain.iterdir()}, {"candidate.mp4", "captions.vtt", "manifest.json"})
            unknown_before = {p.name: p.read_bytes() for p in uncertain.iterdir()}
            with self.assertRaises(FileExistsError):
                write_private_gain_review_packet(gain, run, receipt["attempt_id"], uncertain)
            self.assertEqual({p.name: p.read_bytes() for p in uncertain.iterdir()}, unknown_before)
            # Never configure a digest from that ambiguous path.

            expected = write_private_gain_review_packet(gain, run, receipt["attempt_id"], packet)
            media = {kind: (packet / filename).read_bytes() for kind, filename in
                     (("mp4", "candidate.mp4"), ("vtt", "captions.vtt"))}
            payload = (packet / "manifest.json").read_bytes()
            self.assertEqual(sha256(payload).hexdigest(), expected)
            self.assertEqual(set(p.name for p in packet.iterdir()), {"candidate.mp4", "captions.vtt", "manifest.json"})
            self.assertEqual(json.loads(payload)["receipt"], receipt)
            self.assertFalse((packet / "studio.sqlite3").exists())
            self.assertEqual(media["vtt"], existing_private_gain_assets(gain).path(
                existing_private_gain_assets(gain).get(receipt["caption"]["asset_revision_id"]), verify=True).read_bytes())

            app = Store(root / "ordinary-app")
            settings = {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0",
                        "CUTLINE_V3_PRIVATE_EXPORT_PROFILE": "gain", "CUTLINE_V3_PRIVATE_EXPORT_RUN": run,
                        "CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT": receipt["attempt_id"],
                        "CUTLINE_V3_PRIVATE_GAIN_REVIEW_PACKET": str(packet),
                        "CUTLINE_V3_PRIVATE_GAIN_REVIEW_SHA256": expected}
            with patch.dict("os.environ", settings, clear=True):
                studio = Studio(app, "private-gain-review-test")
                self.assertIsNotNone(studio.v3_private_native_readback)
                status, headers, raw = _call(studio, _ENDPOINT)
                self.assertEqual(status, 200, raw)
                self.assertEqual(headers["Cache-Control"], "private, no-store")
                details = json.loads(raw)
                self.assertEqual((details["profile"], details["technical_status"], details["creative_status"]),
                                 ("gain", "pass", "not_assessed"))
                self.assertEqual(details["receipt_sha256"], digest_json(receipt))
                self.assertEqual(details["render_attempt_id"], receipt["render"]["attempt_id"])
                self.assertEqual(details["verify_attempt_id"], receipt["attempt_id"])
                self.assertTrue(details["native_committed_render_verified"])
                self.assertTrue(details["retained_snapshot"])
                self.assertNotIn("native_same_attempt_verified", details)
                self.assertNotIn(str(legacy.root).encode(), raw)
                for flag in ("publication_authorized", "production_qualified", "provider_dispatch_authorized"):
                    self.assertIs(details[flag], False)
                self.assertEqual(_call(studio, _ENDPOINT, auth=False)[0], 401)
                self.assertEqual(_call(studio, "/reviews")[0], 200)
                self.assertIn(b"private-native-evidence", _call(studio, "/reviews")[2])
                self.assertEqual(_call(studio, f"/api/v3/runs/{run}")[0], 404)
                wrong = f"{_ENDPOINT}/{'0' * 64}/mp4"
                with patch.object(_PacketAssets, "check_bytes", side_effect=AssertionError("Wrong pin opened media")), patch(
                        "cutline.v3.private_native_readback._seal", side_effect=AssertionError("Wrong pin opened media")):
                    bad = _call(studio, wrong)
                    self.assertEqual(bad[0], 404)
                self.assertNotIn(run.encode(), bad[2])
                self.assertNotIn(str(packet).encode(), bad[2])
                foreign_scope = studio.workspaces.create("Another workspace")
                self.assertEqual(_call(studio, _ENDPOINT, workspace=foreign_scope)[::2], bad[::2])
                with patch.dict("os.environ", {"CUTLINE_V3_PRIVATE_GAIN_REVIEW_PACKET": str(interrupted)}):
                    # Still supplies the digest from the successful real
                    # packet for this same run/attempt: an interrupted copy
                    # cannot be pinned or served, even with an honest digest.
                    half = Studio(app, "private-gain-review-test")
                    self.assertIsNone(half.v3_private_native_readback)
                    self.assertEqual(_call(half, _ENDPOINT)[::2], bad[::2])
                    self.assertEqual(_call(half, details["downloads"]["mp4"]["path"])[::2], bad[::2])
                with patch.dict("os.environ", {"CUTLINE_V3_PRIVATE_GAIN_REVIEW_SHA256": "f" * 64}):
                    self.assertEqual(_call(Studio(app, "private-gain-review-test"), _ENDPOINT)[::2], bad[::2])
                with patch.dict("os.environ", {"CUTLINE_V3_PRIVATE_EXPORT_VAULT": str(legacy.root)}):
                    self.assertEqual(_call(Studio(app, "private-gain-review-test"), _ENDPOINT)[::2], bad[::2])

                for kind, entry in details["downloads"].items():
                    code, headers, data = _call(studio, entry["path"])
                    self.assertEqual((code, data), (200, media[kind]))
                    self.assertEqual(headers["ETag"], '"' + sha256(data).hexdigest() + '"')
                    self.assertEqual(headers["Cache-Control"], "private, no-store")
                    self.assertEqual(_call(studio, entry["path"], method="HEAD")[::2], (200, b""))
                    self.assertEqual(_call(studio, entry["path"], range_="bytes=0-3")[::2], (206, data[:4]))
                    self.assertEqual(_call(studio, entry["path"], workspace=foreign_scope)[::2], bad[::2])
                path = details["downloads"]["mp4"]["path"]
                code, _, abort = _call(studio, path, consume=False)
                try:
                    self.assertEqual(code, 200)
                    self.assertEqual(_call(studio, path)[::2], bad[::2])
                finally:
                    abort.close()
                self.assertEqual(_call(studio, path, range_="bytes=0-3")[::2], (206, media["mp4"][:4]))

                # Deleting/replacing a packet member invalidates the latched
                # snapshot before any sought or full response releases bytes.
                target = packet / "captions.vtt"
                target.chmod(0o600)
                tampered = bytearray(media["vtt"])
                tampered[-1] ^= 1
                target.write_bytes(tampered)
                target.chmod(0o400)
                self.assertEqual(_call(studio, path)[::2], bad[::2])
                self.assertEqual(_call(studio, _ENDPOINT)[::2], bad[::2])
                # A fresh startup pins the changed inode metadata, but still
                # cannot vouch for the member bytes against the old receipt.
                self.assertEqual(_call(Studio(app, "private-gain-review-test"), path)[::2], bad[::2])

            self.assertEqual(reopen_private_gain_execution(gain, run), receipt)
            with legacy.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            network.assert_not_called()
