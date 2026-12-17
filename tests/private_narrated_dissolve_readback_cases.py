"""Auth/streaming witness reusing #298's real completed transition fixture."""
from hashlib import sha256
import json
from unittest.mock import patch
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.server import Studio
from cutline.v3 import private_narrated_dissolve_review_bundle as review_packet
from cutline.v3.execution import digest_json
from cutline.v3.private_gain_review_bundle import _PacketAssets
from cutline.v3.private_gain_vault import existing_private_gain_assets
from cutline.v3.private_narrated_dissolve_review_bundle import write_private_narrated_dissolve_review_packet
from test_v3_private_gain_review_packet import _call, _ENDPOINT


def exercise_narrated_dissolve_readback(case, root, worker_store, run, held, receipt):
    output = root / "selected-narrated-dissolve-packet"
    with case.assertRaises(Conflict):
        write_private_narrated_dissolve_review_packet(worker_store, held, receipt["attempt_id"], output)
    case.assertFalse(output.exists())
    with case.assertRaises(Conflict):
        write_private_narrated_dissolve_review_packet(worker_store, run, receipt["caption"]["attempt_id"], output)
    case.assertFalse(output.exists())
    with case.assertRaises(Conflict):
        write_private_narrated_dissolve_review_packet(
            worker_store, run, receipt["attempt_id"], worker_store.root / "must-not-mount")
    # The real terminal reopen succeeds. Replace the actual Verify JSON in
    # its gap before the authoring snapshot, preserving length and DB pins.
    # A semantic receipt replay alone would not detect the replaced bytes.
    reader = existing_private_gain_assets(worker_store)
    report = reader.get(receipt["verification"]["revision_id"])
    report_path = reader.path(report, verify=True)
    report_bytes = report_path.read_bytes()
    backup = report_path.with_name(report_path.name + ".packet-fixture-saved")
    genuine_reopen = review_packet.reopen_private_narrated_dissolve

    def replace_report_after_reopen(*args, **kwargs):
        verified = genuine_reopen(*args, **kwargs)
        case.assertEqual(verified, receipt)
        report_path.rename(backup)
        report_path.write_bytes(bytes(len(report_bytes)))
        return verified

    try:
        with patch.object(review_packet, "reopen_private_narrated_dissolve",
                          side_effect=replace_report_after_reopen) as after_reopen:
            with case.assertRaises((Conflict, OSError)):
                write_private_narrated_dissolve_review_packet(worker_store, run, receipt["attempt_id"], output)
        after_reopen.assert_called_once()
        case.assertTrue(backup.is_file())  # The real custody interleave happened.
        case.assertEqual(report_path.stat().st_size, len(report_bytes))
        case.assertFalse(output.exists())
    finally:
        if backup.exists():
            backup.replace(report_path)
    case.assertEqual(reader.path(report, verify=True).read_bytes(), report_bytes)
    digest = write_private_narrated_dissolve_review_packet(worker_store, run, receipt["attempt_id"], output)
    case.assertEqual(sha256((output / "manifest.json").read_bytes()).hexdigest(), digest)
    case.assertEqual(set(p.name for p in output.iterdir()), {"candidate.mp4", "captions.vtt", "manifest.json"})
    expected = {key: reader.path(reader.get(pin["revision_id"]), verify=True).read_bytes()
                for key, pin in (("mp4", receipt["media"]), ("vtt", receipt["caption"]["asset"]))}

    app_store = Store(root / "narrated-dissolve-review-app")
    environment = {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0",
                   "CUTLINE_V3_PRIVATE_EXPORT_PROFILE": "narrated_dissolve",
                   "CUTLINE_V3_PRIVATE_EXPORT_RUN": run,
                   "CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT": receipt["attempt_id"],
                   "CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_PACKET": str(output),
                   "CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_SHA256": digest}
    with patch.dict("os.environ", environment, clear=True):
        studio = Studio(app_store, "private-dissolve-readback-fixture")
        status, header, raw = _call(studio, _ENDPOINT)
        case.assertEqual(status, 200, raw)
        case.assertEqual(header["Cache-Control"], "private, no-store")
        body = json.loads(raw)
        case.assertEqual((body["profile"], body["measured_frames"], body["technical_status"], body["creative_status"]),
                         ("narrated_dissolve", 450, "pass", "not_assessed"))
        case.assertTrue(body["native_committed_render_verified"])
        case.assertTrue(body["retained_snapshot"])
        case.assertNotIn("native_same_attempt_verified", body)
        case.assertEqual(body["caption_attempt_id"], receipt["caption"]["attempt_id"])
        case.assertEqual(body["render_attempt_id"], receipt["render_attempt_id"])
        case.assertEqual(body["verify_attempt_id"], receipt["attempt_id"])
        case.assertEqual(body["receipt_sha256"], digest_json(receipt))
        case.assertNotIn("receipt", body)
        case.assertNotIn(str(worker_store.root).encode(), raw)
        case.assertFalse(body["publication_authorized"])
        case.assertFalse(body["production_qualified"])
        case.assertFalse(body["provider_dispatch_authorized"])
        case.assertEqual(_call(studio, _ENDPOINT, auth=False)[0], 401)
        case.assertEqual(_call(studio, f"/api/v3/runs/{run}")[0], 404)
        case.assertIn(b"private-native-evidence", _call(studio, "/reviews")[2])
        with patch.object(_PacketAssets, "check_bytes", side_effect=AssertionError("Wrong packet pin opened media")), patch(
                "cutline.v3.private_native_readback._seal", side_effect=AssertionError("Wrong packet pin opened media")):
            bad = _call(studio, f"{_ENDPOINT}/{'0' * 64}/vtt")
        case.assertEqual(bad[0], 404)
        case.assertNotIn(run.encode(), bad[2])
        case.assertNotIn(str(output).encode(), bad[2])
        other = studio.workspaces.create("Other owner workspace")
        case.assertEqual(_call(studio, _ENDPOINT, workspace=other)[::2], bad[::2])
        for unsafe in ({"CUTLINE_V3_PRIVATE_EXPORT_VAULT": str(worker_store.root)},
                       {"CUTLINE_V3_PRIVATE_GAIN_REVIEW_SHA256": "f" * 64},
                       {"CUTLINE_V3_PRIVATE_GAIN_REVIEW_PACKET": str(output)},
                       {"CUTLINE_V3_PRIVATE_EXPORT_PROFILE": "gain"},
                       {"CUTLINE_V3_PRIVATE_EXPORT_PROFILE": "dissolve"},
                       {"CUTLINE_V3_PRIVATE_EXPORT_RUN": str(uuid4())},
                       {"CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT": receipt["caption"]["attempt_id"]}):
            with patch.dict("os.environ", unsafe):
                cold = Studio(app_store, "private-dissolve-readback-fixture")
                case.assertIsNone(cold.v3_private_native_readback)
                case.assertEqual(_call(cold, _ENDPOINT)[::2], bad[::2])
        for kind, entry in body["downloads"].items():
            code, headers, data = _call(studio, entry["path"])
            case.assertEqual((code, data), (200, expected[kind]))
            case.assertEqual((entry["sha256"], entry["bytes"]), (sha256(data).hexdigest(), len(data)))
            case.assertEqual(headers["ETag"], '"' + entry["sha256"] + '"')
            case.assertEqual(headers["Cache-Control"], "private, no-store")
            case.assertEqual(_call(studio, entry["path"], method="HEAD")[::2], (200, b""))
            case.assertEqual(_call(studio, entry["path"], range_="bytes=0-3")[::2], (206, data[:4]))
            case.assertEqual(_call(studio, entry["path"], workspace=other)[::2], bad[::2])
        vtt = output / "captions.vtt"
        vtt.chmod(0o600)
        wire = bytearray(expected["vtt"])
        wire[-1] ^= 1
        vtt.write_bytes(wire)
        vtt.chmod(0o400)
        for readback in (studio, Studio(app_store, "private-dissolve-readback-fixture")):
            case.assertEqual(_call(readback, _ENDPOINT)[::2], bad[::2])
            case.assertEqual(_call(readback, body["downloads"]["mp4"]["path"], range_="bytes=0-3")[::2], bad[::2])
