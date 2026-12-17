"""Hosted actual private Render coverage for source-relative visual intervals."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.hard_cut_native_intervals import SCHEMA, _slot, valid_private_visual_interval_record
from cutline.v3.media_probe import MediaError, ToolRunner, probe_video
from cutline.v3.private_claimed_export import (
    _load, private_claimed_export_handlers, private_claimed_render, reopen_private_claimed_export,
)
from cutline.v3.private_claimed_revision import compile_private_claimed_export
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest


_FRAMES, _CUT = 450, 224
_FIRST, _LAST = 80, 139
_CODE = "FINAL_VISUAL_INTERVAL_HELD"


def _effect(label, output, kind):
    if kind == "black":
        return f"{label}drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='between(n,{_FIRST},{_LAST})'{output}"
    if kind == "held":
        return (f"{label}split[seen][keep];"
                f"[seen][keep]freezeframes=first={_FIRST}:last={_LAST}:replace={_FIRST - 1}{output}")
    raise AssertionError("Expected one explicit synthetic interval.")


def _visual(root, stem, marker, *, authored=None):
    bright = {0, 2, 3, 6 + marker, *(11 + n for n in range(5) if n != marker)}
    filters = [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
               f"w=4:h=4:color={'white' if i in bright else 'black'}:t=fill" for i in range(16)]
    # Clear temporal changes well away from the calibrated center code.
    filters.append("drawbox=x=32:y=80:w=288:h=640:color=white:t=fill:enable='lt(mod(n,12),6)'")
    chain = ",".join(filters)
    graph = f"[0:v:0]{chain}[v]" if authored is None else (
        f"[0:v:0]{chain}[base];" + _effect("[base]", "[v]", authored))
    path = root / (stem + ".mp4")
    ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
        "color=c=gray:size=720x1280:rate=30:duration=8", "-filter_complex_threads", "1", "-filter_complex", graph,
        "-map", "[v]", "-an", "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "18",
        "-bf", "0", "-pix_fmt", "yuv420p", "-video_track_timescale", "15360", path.name], cwd=root, timeout=45)
    return path


def _manifest():
    request = fixture_manifest(2)
    request["duration_policy"].update(target_frames=_FRAMES, minimum_frames=_FRAMES)
    request["timeline"].update(duration_frames=_FRAMES)
    request["timeline"]["video"][0].update(start_frame=0, duration_frames=_CUT)
    request["timeline"]["video"][1].update(start_frame=_CUT, duration_frames=_FRAMES - _CUT)
    request["audio"][0]["planned_duration_frames"] = _FRAMES
    request["timeline"]["audio"][0]["duration_frames"] = _FRAMES
    return request


class VisualIntervalConservativeControls(unittest.TestCase):
    def test_low_motion_is_inconclusive_and_default_handlers_stay_unmodified(self):
        frame = bytes([128]) * (24 * 24)
        self.assertEqual(_slot([frame] * 60, [frame] * 60), (None, False))
        self.assertIs(private_claimed_export_handlers()["render"], private_claimed_render)
        with self.assertRaises(ValueError):
            private_claimed_export_handlers(visual_intervals="true")
        self.assertTrue(valid_private_visual_interval_record({"schema_version": SCHEMA, "status": "inconclusive",
            "reason": "unsupported_profile", "frames": 0}, 721))
        self.assertFalse(valid_private_visual_interval_record({"schema_version": SCHEMA, "status": "pass",
            "reason": "unsupported_profile", "frames": 450}, 450))


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media")
class PrivateClaimedVisualIntervalHostedTest(unittest.TestCase):
    def test_real_private_render_rejects_only_clear_final_black_and_freeze_defects(self):
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.enterContext(TemporaryDirectory()))
        legacy = Store(root / "workspace", allow_legacy_key=False)
        scope = TrustedScope("owner", "default")
        store = V3Store(legacy, scope, private_claimed_worker=True)
        assets = AssetStore(store)
        first = _visual(root, "moving-a", 4)
        second = _visual(root, "moving-b", 1)
        a = assets.ingest(first, asset_id="shot_0", kind="video", metadata=probe_video(first),
                          provenance="synthetic_offline")
        b = assets.ingest(second, asset_id="shot_1", kind="video", metadata=probe_video(second),
                          provenance="synthetic_offline")
        self._execute(store, (a, b), key="baseline-on-to-off", verify_scan=False)
        self._execute(store, (a, b), key="baseline-off-to-on", render_scan=False, verify_scan=True)
        for kind in ("black", "held"):
            with self.subTest(interval=kind):
                self._execute(store, (a, b), key="final-" + kind, defect=kind)
                path = _visual(root, "authored-" + kind, 4, authored=kind)
                selected = assets.ingest(path, asset_id="shot_0", kind="video", metadata=probe_video(path),
                                         provenance="synthetic_offline")
                self.assertNotEqual(selected.sha256, a.sha256)
                self._execute(store, (selected, b), key="authored-" + kind)
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        network.assert_not_called()

    def _execute(self, store, pins, *, key, defect=None, render_scan=True, verify_scan=None):
        compile_result = compile_private_claimed_export(canonical(_manifest()), capabilities=offline_profiles(),
            scope=store.scope, asset_bindings={asset.asset_id: asset.revision_id for asset in pins})
        self.assertTrue(compile_result.valid, compile_result.issues)
        revision = compile_result.revision
        run = store.create(revision, request_id="visual-interval-" + key)
        render, = (node for node in revision.nodes if node.kind == "render")
        verify, = (node for node in revision.nodes if node.kind == "verify")
        worker = Worker(store, handlers=private_claimed_export_handlers(visual_intervals=render_scan))
        original_tool = ToolRunner.run
        observed, failures = [], []
        native_render = worker.handlers["render"]

        def candidate_only(runner, tool, args, **kwargs):
            argv = tuple(args)
            if (tool == "ffmpeg" and argv[-1] == "candidate.mp4" and "mixed.wav" in argv
                    and "-c:a" in argv and defect is not None):
                i = argv.index("-filter_complex") + 1
                chain = argv[i]
                self.assertTrue(chain.endswith("[outv]"))
                changed = chain[:-len("[outv]")] + "[joined];" + _effect("[joined]", "[outv]", defect)
                argv = (*argv[:i], changed, *argv[i + 1:])
                observed.append(defect)
            return original_tool(runner, tool, argv, **kwargs)

        def record_hold(context, destination):
            try:
                return native_render(context, destination)
            except MediaError as held:
                failures.append((context.claim.attempt_id, held.code, held.message))
                raise

        worker.handlers["render"] = record_hold
        if verify_scan is None:
            with patch.object(ToolRunner, "run", candidate_only):
                worker.run_until_idle(run)
        else:
            self.assertIsNone(defect)
            self.assertIsNot(verify_scan, render_scan)
            with patch.object(ToolRunner, "run", candidate_only):
                for _ in range(32):
                    if store.artifact_for_run(run, "_render") is not None:
                        break
                    self.assertTrue(worker.tick(run))
            render_id = store.artifact_for_run(run, "_render")
            self.assertIsNotNone(render_id, store.get_run(run)["public_error"])
            self.assertIsNone(store.artifact_for_run(run, "_verification"))
            retained = worker.assets.get(render_id)
            worker.assets.path(retained, verify=True)
            with store.tx(False) as cx:
                attempt, = cx.execute("SELECT id FROM v3_attempts WHERE run_id=? AND node_id=? AND state='completed'",
                                      (run, render.node_id)).fetchone()
                record = _load(cx, attempt)
                self.assertEqual("visual_intervals" in record, render_scan)
                self.assertIsNone(cx.execute("SELECT id FROM v3_attempts WHERE run_id=? AND node_id=?",
                                             (run, verify.node_id)).fetchone())
            legacy = Store(store.root, allow_legacy_key=False, require_existing=True)
            store = V3Store(legacy, store.scope, initialize=False, private_claimed_worker=True)
            worker = Worker(store, handlers=private_claimed_export_handlers(visual_intervals=verify_scan))
            self.assertEqual(worker.assets.get(render_id), retained)
            worker.assets.path(retained, verify=True)
            worker.run_until_idle(run)
            self.assertEqual(store.artifact_for_run(run, "_render"), render_id)
            with store.tx(False) as cx:
                self.assertEqual(_load(cx, attempt), record)
        view = store.get_run(run)
        for pin in pins:
            self.assertEqual(store.artifact_for_run(run, pin.asset_id), pin.revision_id)
            worker.assets.path(pin, verify=True)
        self.assertIsNotNone(store.artifact_for_run(run, "_timeline"))
        with store.tx(False) as cx:
            attempts = cx.execute("SELECT node_id,id,state FROM v3_attempts WHERE run_id=? "
                                  "AND node_id IN (?,?) ORDER BY rowid", (run, render.node_id, verify.node_id)).fetchall()
            if defect:
                self.assertEqual(observed, [defect])
                attempt, = attempts
                self.assertEqual((attempt[0], attempt[2]), (render.node_id, "failed"))
                self.assertIsNone(_load(cx, attempt[1]))
            else:
                self.assertEqual([(r[0], r[2]) for r in attempts],
                                 [(render.node_id, "completed"), (verify.node_id, "completed")])
        if defect:
            detail = "black" if defect == "black" else "frozen"
            self.assertEqual(view["state"], "hold", view["public_error"])
            self.assertEqual(len(failures), 1, view["public_error"])
            self.assertEqual(failures[0][:2], (attempt[1], _CODE))
            self.assertIn(detail, failures[0][2])
            self.assertIsNone(store.artifact_for_run(run, "_render"))
            self.assertIsNone(store.artifact_for_run(run, "_verification"))
            self.assertIsNone(reopen_private_claimed_export(store, run, attempt[1]))
            with self.assertRaises(APIError) as unavailable:
                V3API(store.legacy, store.scope, enabled=True).run(run)
            self.assertEqual(unavailable.exception.code, "RUN_UNAVAILABLE")
        else:
            self.assertEqual(view["state"], "review", view["public_error"])
            receipt = reopen_private_claimed_export(store, run, attempts[1][1])
            self.assertIsNotNone(receipt)
            if render_scan:
                self.assertEqual(receipt["measurements"]["visual_intervals"], {"schema_version": SCHEMA,
                    "status": "no_clear_contradiction", "reason": "bounded_source_comparison", "frames": _FRAMES})
            else:
                self.assertNotIn("visual_intervals", receipt["measurements"])
            self.assertFalse(receipt["publication_authorized"])
