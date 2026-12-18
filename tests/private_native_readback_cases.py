"""Hosted WSGI readback witness for the actual completed private media receipts."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import os
import shutil
import sqlite3
from unittest.mock import patch
from uuid import uuid4

from cutline.db import Store
from cutline.media import MediaError as LegacyMediaError
from cutline.server import Studio
from cutline.v3.execution import digest_json


def exercise_private_readback(case, app_root, vault, receipt, *, profile, probe_custody=True,
                              original_narration=None, held_verify=None, unready_attempts=(), exact_media=None):
    # These successful isolated fixtures have finished using that database.
    # Prepare the same immutable receipt/bytes as a quiescent serving copy.
    with closing(sqlite3.connect(vault.db, isolation_level=None)) as checkpoint:
        case.assertEqual(checkpoint.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        case.assertEqual(checkpoint.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
    vault.db.chmod(0o600)
    endpoint = "/api/v3/private-native-export"
    environment = {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0",
                   "CUTLINE_V3_PRIVATE_EXPORT_VAULT": str(vault.root),
                   "CUTLINE_V3_PRIVATE_EXPORT_PROFILE": profile,
                   "CUTLINE_V3_PRIVATE_EXPORT_RUN": receipt["run_id"],
                   "CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT": receipt["attempt_id"]}
    main = Store(app_root)
    before = vault.db.read_bytes()

    def call(studio, path, *, auth=True, scope="default", method="GET", range_=None, consume=True):
        headers = {"PATH_INFO": path, "REQUEST_METHOD": method, "QUERY_STRING": "", "wsgi.input": BytesIO(),
                   "CONTENT_LENGTH": "0", "HTTP_HOST": "localhost", "wsgi.url_scheme": "http",
                   "HTTP_AUTHORIZATION": studio.credential if auth and studio.credential else "",
                   "HTTP_COOKIE": "" if scope == "default" else "reelfurnace-workspace=" + scope,
                   "HTTP_X_CUTLINE_WORKSPACE": scope, "HTTP_X_CUTLINE_REVIEW_SCOPE": f"owner/{scope}"}
        if range_:
            headers["HTTP_RANGE"] = range_
        meta = []
        response = studio(headers, lambda status, fields: meta.extend((int(status.split()[0]), dict(fields))))
        return (*meta, b"".join(response) if consume else response)

    with patch.dict("os.environ", environment, clear=True):
        studio = Studio(main, "private-native-readback-qa")
        status, headers, raw = call(studio, endpoint)
        case.assertEqual(status, 200, raw)
        result = json.loads(raw)
        case.assertEqual(headers["Cache-Control"], "private, no-store")
        case.assertEqual(result["receipt_sha256"], digest_json(receipt))
        case.assertEqual(result["execution_revision_id"], receipt["execution_revision_id"])
        case.assertEqual(result["verify_attempt_id"], receipt["attempt_id"])
        case.assertEqual((result["profile"], result["technical_status"], result["creative_status"]),
                         (profile, "pass", "not_assessed"))
        if profile == "dissolve":
            case.assertEqual(result["measured_frames"], 450)
        case.assertFalse(result["production_qualified"])
        case.assertFalse(result["publication_authorized"])
        case.assertFalse(result["provider_dispatch_authorized"])
        case.assertEqual(call(studio, endpoint, auth=False)[0], 401)
        for kind, label in (("mp4", "_render"), ("vtt", "_captions")):
            item = result["downloads"][kind]
            case.assertEqual(item["revision_id"], receipt["assets"][label]["asset_revision_id"])
            status, headers, body = call(studio, item["path"])
            case.assertEqual(status, 200, body)
            case.assertEqual((sha256(body).hexdigest(), len(body)), (item["sha256"], item["bytes"]))
            if exact_media is not None:
                case.assertEqual(body, exact_media[kind])
            case.assertEqual(headers["ETag"], '"' + item["sha256"] + '"')
            case.assertEqual(headers["Cache-Control"], "private, no-store")
            head, headers, empty = call(studio, item["path"], method="HEAD")
            case.assertEqual((head, empty), (200, b""))
            case.assertEqual(headers["ETag"], '"' + item["sha256"] + '"')
            case.assertEqual(headers["Cache-Control"], "private, no-store")
            case.assertEqual(headers["Content-Length"], str(item["bytes"]))
            invalid, headers, _ = call(studio, item["path"], range_="bytes=999999999999-")
            case.assertEqual(invalid, 416)
            case.assertEqual(headers["Content-Range"], f'bytes */{item["bytes"]}')
            # HEAD and 416 must free the one held sealed download slot.
            good, _, prefix = call(studio, item["path"], range_="bytes=0-3")
            case.assertEqual((good, prefix), (206, body[:4]))
            ordinary = f'/api/v3/runs/{receipt["run_id"]}/exports/{item["revision_id"]}'
            case.assertEqual(call(studio, ordinary)[0], 404)
        bad_digest = call(studio, f"{endpoint}/{'0'*64}/mp4")
        case.assertEqual(bad_digest[0], 404)
        case.assertNotIn(receipt["run_id"].encode(), bad_digest[2])
        other = studio.workspaces.create("Other workspace")
        case.assertEqual(call(studio, endpoint, scope=other)[::2], bad_digest[::2])
        if exact_media is not None:
            for item in result["downloads"].values():
                case.assertEqual(call(studio, item["path"], scope=other)[::2], bad_digest[::2])
                case.assertEqual(call(studio, item["path"], auth=False)[0], 401)
        for unready_run, unready_attempt in unready_attempts:
            with patch.dict("os.environ", {"CUTLINE_V3_PRIVATE_EXPORT_RUN": unready_run,
                    "CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT": unready_attempt}):
                unready = Studio(main, "private-native-readback-qa")
                case.assertEqual(call(unready, endpoint)[::2], bad_digest[::2])
                for item in result["downloads"].values():
                    case.assertEqual(call(unready, item["path"])[::2], bad_digest[::2])
        if original_narration is not None:
            original = original_narration.read_bytes()
            try:
                original_narration.write_bytes(original[:-1])
                # The real completed narrated receipt must lose custody if its
                # original raw speech changes, not leak that custody reason.
                case.assertEqual(call(studio, endpoint)[::2], bad_digest[::2])
                for item in result["downloads"].values():
                    case.assertEqual(call(studio, item["path"])[::2], bad_digest[::2])
            finally:
                original_narration.write_bytes(original)
            case.assertEqual(call(studio, endpoint)[0], 200)
        if probe_custody:
            from cutline.v3 import private_claimed_export as native
            from cutline.v3.private_native_readback import _SealedDownload

            url = result["downloads"]["mp4"]["path"]
            open_status, _, never_started = call(studio, url, consume=False)
            try:
                case.assertEqual(open_status, 200)
                case.assertEqual(call(studio, url)[::2], bad_digest[::2])  # One sealed stream is held.
            finally:
                never_started.close()
            case.assertEqual(list(never_started), [])
            case.assertEqual(call(studio, url)[0], 200)  # Still retaining never_started.

            original_open = _SealedDownload.open
            duplicates = []

            class ShortRead:
                """Use the real sealed descriptor, but split its bounded stream."""
                def __init__(self, raw):
                    self.raw = raw

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    self.raw.close()

                def seek(self, *args):
                    return self.raw.seek(*args)

                def read(self, amount):
                    return self.raw.read(min(amount, 4))

            def open_short(snapshot, mode):
                original = original_open(snapshot, mode)
                duplicates.append(original)
                return ShortRead(original)

            request_range = "bytes=0-7"
            with patch.object(_SealedDownload, "open", open_short):
                open_status, _, started = call(studio, url, range_=request_range, consume=False)
                try:
                    case.assertEqual(open_status, 206)
                    case.assertEqual(len(next(iter(started))), 4)
                    case.assertFalse(duplicates[-1].closed)
                    case.assertEqual(call(studio, url)[::2], bad_digest[::2])
                finally:
                    started.close()
                case.assertTrue(duplicates[-1].closed)
            case.assertEqual(list(started), [])
            case.assertEqual(call(studio, url)[0], 200)  # Still retaining started.

            open_status, _, exactly_once = call(studio, url, range_="bytes=0-3", consume=False)
            case.assertEqual(open_status, 206)
            case.assertEqual(len(next(iter(exactly_once))), 4)
            case.assertEqual(call(studio, url)[0], 200)  # No close()/second next() was needed.
            case.assertEqual(list(exactly_once), [])

            self_vault = vault.root / "v3" / "assets"
            saved_assets = vault.root / "v3" / "assets-original"
            restore_pair = native._paired_document

            def interrupted_directories(*args, **kwargs):
                # Delete the pathname after preflight and directory fd
                # acquisition. Real native readers must never recreate it.
                self_vault.rename(saved_assets)
                try:
                    return restore_pair(*args, **kwargs)
                finally:
                    case.assertFalse(self_vault.exists())
                    saved_assets.rename(self_vault)

            with patch.object(native, "_paired_document", side_effect=interrupted_directories):
                case.assertEqual(call(studio, endpoint)[::2], bad_digest[::2])
            vtt = self_vault / (result["downloads"]["vtt"]["revision_id"] + ".vtt")
            raw_vtt = vtt.read_bytes()
            try:
                vtt.write_bytes(bytes([raw_vtt[0] ^ 1]) + raw_vtt[1:])
                case.assertEqual(call(studio, endpoint)[::2], bad_digest[::2])
                case.assertEqual(call(studio, result["downloads"]["mp4"]["path"])[::2], bad_digest[::2])
            finally:
                vtt.write_bytes(raw_vtt)
            wrong_profile = "narrated" if profile == "silent" else "silent"
            with patch.dict("os.environ", {"CUTLINE_V3_PRIVATE_EXPORT_PROFILE": wrong_profile}):
                wrong = Studio(main, "private-native-readback-qa")
                case.assertEqual(call(wrong, endpoint)[::2], bad_digest[::2])
            if held_verify:
                held_run, held_attempt = held_verify
                with patch.dict("os.environ", {"CUTLINE_V3_PRIVATE_EXPORT_RUN": held_run,
                        "CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT": held_attempt}):
                    held = Studio(main, "private-native-readback-qa")
                    case.assertEqual(call(held, endpoint)[::2], bad_digest[::2])
            # Legacy MediaError is not a ValueError. Keep this transport
            # compatibility exception opaque as well as actual native errors.
            with patch("cutline.v3.private_claimed_export.reopen_completed_private_export_snapshot",
                       side_effect=LegacyMediaError("private internal media detail")):
                case.assertEqual(call(studio, endpoint)[::2], bad_digest[::2])
            with patch("cutline.v3.private_native_readback._MAX_MEDIA", result["downloads"]["mp4"]["bytes"] - 1):
                case.assertEqual(call(studio, endpoint)[::2], bad_digest[::2])
            path = vault.root / "v3" / "assets" / (result["downloads"]["mp4"]["revision_id"] + ".mp4")
            original = path.read_bytes()
            answer = call(studio, result["downloads"]["mp4"]["path"], range_="bytes=0-23", consume=False)
            try:
                case.assertEqual(answer[0], 206)
                # Mutate the retained path after authorization but before WSGI
                # starts streaming. The already sealed response stays exact;
                # any new metadata/download request fails closed.
                path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                case.assertEqual(b"".join(answer[2]), original[:24])
                case.assertEqual(call(studio, endpoint)[::2], bad_digest[::2])
                case.assertEqual(call(studio, result["downloads"]["mp4"]["path"])[::2], bad_digest[::2])
            finally:
                # Release the one active stream capability before later reads.
                del answer
                path.write_bytes(original)
            vault.root.chmod(0o750)
            try:
                case.assertEqual(call(studio, endpoint)[::2], bad_digest[::2])
            finally:
                vault.root.chmod(0o700)
            with patch.dict("os.environ", {"CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT": str(uuid4())}):
                stale = Studio(main, "private-native-readback-qa")
                case.assertEqual(call(stale, endpoint)[::2], bad_digest[::2])
            with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE": "1"}):
                live = Studio(main, "private-native-readback-qa")
                case.assertEqual(call(live, endpoint)[::2], bad_digest[::2])
            with patch.dict("os.environ", {"CUTLINE_PUBLIC_SIGNUP": "1"}):
                public = Studio(main, "private-native-readback-qa")
                case.assertIsNone(public.v3_private_native_readback)
            # Distinct path names alone cannot lend the app or another vault
            # database. Also forbid reusing a latched config after replacement.
            alias = vault.root / "db-hardlink"
            os.link(vault.db, alias)
            try:
                linked = Studio(main, "private-native-readback-qa")
                case.assertIsNone(linked.v3_private_native_readback)
                case.assertEqual(call(linked, endpoint)[::2], bad_digest[::2])
            finally:
                alias.unlink()
            held_app = Studio(main, "private-native-readback-qa")
            case.assertEqual(call(held_app, endpoint)[0], 200)
            displaced = vault.root / "database-original"
            vault.db.rename(displaced)
            try:
                shutil.copy2(displaced, vault.db)
                case.assertEqual(call(held_app, endpoint)[::2], bad_digest[::2])
            finally:
                vault.db.unlink()
                displaced.rename(vault.db)
            linked_app_vault = vault.root.parent / "linked-app-vault"
            linked_app_vault.mkdir(mode=0o700)
            (linked_app_vault / "v3" / "assets").mkdir(mode=0o700, parents=True)
            # File identity is shared with the ordinary writer even though
            # this directory was not under the ordinary app root.
            os.link(main.db, linked_app_vault / "studio.sqlite3")
            try:
                with patch.dict("os.environ", {"CUTLINE_V3_PRIVATE_EXPORT_VAULT": str(linked_app_vault)}):
                    linked_app = Studio(main, "private-native-readback-qa")
                    case.assertIsNone(linked_app.v3_private_native_readback)
            finally:
                (linked_app_vault / "studio.sqlite3").unlink()
    with patch.dict("os.environ", {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1"}, clear=True):
        disabled = Studio(main, "private-native-readback-qa")
        case.assertEqual(call(disabled, endpoint)[::2], bad_digest[::2])
    case.assertEqual(vault.db.read_bytes(), before)
