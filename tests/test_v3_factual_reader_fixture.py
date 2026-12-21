"""Private #92 fixture prototype; run only on separate hosted QA lane.

Authored visual/audio comparator controls, not human listening, ASR, source
approval, motion-coverage proof, or normal app enablement.
"""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import unittest
import wave
from unittest.mock import patch

from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import canonical, digest_json
from cutline.v3.media_probe import ToolRunner, probe_audio, probe_video, sha256_file
from cutline.v3.render import offline_handlers
from cutline.v3.review_factual_evidence import CurrentCensus, Locus, PinnedSource, VerifiedComparison
from cutline.v3.review_factual_reader import (
    COMPARISON, Deck, Enrollment, _identity_and_current, _inventory_digest, read_private_factual_projection,
)
from cutline.v3.review_service import RATING_ATTESTATION
from cutline.v3.timeline import validate_timeline
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest
from factual_caption_companion_fixture import make_companion
import test_v3_director_execution as bridge
import test_v3_factual_diagnostics as native


_TRUE = "The marker crossed at twenty-four seconds."
_FALSE = "The marker crossed at forty-two seconds."
_BENCH = b"Authored fixture ledger revision 1. The marker crossed at twenty-four seconds.\n"
_ARCHIVE = PinnedSource("bench", "bench-1", sha256(_BENCH).hexdigest(),
                        "marker-claim", sha256(_TRUE.encode()).hexdigest())
_SCANNER, _METHOD, _COMPARE = "fixture-scanner-92", "marker-forward-windows-v1", "fixture-oracle-92"
_CROP = (144, 96, 30, 24)
_DIGITS = {"2": frozenset((0, 1, 3, 4, 6)), "4": frozenset((1, 2, 3, 5))}
_SEG = ((13, 6, 26, 7), (40, 14, 7, 18), (40, 39, 7, 18),
        (13, 33, 26, 7), (4, 39, 7, 18), (4, 14, 7, 18), (13, 59, 26, 7))
_MARKER_FRAME = 12
_CLAIM = "marker-crossing"
_FIXED_NATIVE_SAMPLES = 64000


def _digit_filter(digits):
    w, h, ox, oy = _CROP
    layers = [f"drawbox=x={ox}:y={oy}:w={w}:h={h}:color=black:t=fill"]
    for i, numeral in enumerate(digits):
        for j in sorted(_DIGITS[numeral]):
            x, y, dw, dh = _SEG[j]
            layers.append(f"drawbox=x={ox + x + i * 64}:y={oy + y}:w={dw}:h={dh}:color=white:t=fill")
    return ",".join((*layers, "format=yuv420p"))


def _decode_number(pixels):
    w, h, _, _ = _CROP
    if len(pixels) != w * h:
        raise AssertionError("No exact retained marker crop.")
    decoded = ""
    for i in range(2):
        on = set()
        for j, (x, y, dw, dh) in enumerate(_SEG):
            normal_x = x + i * 64 + dw // 2
            normal_y = y + dh // 2
            level = pixels[normal_y * w + normal_x]
            if level >= 190:
                on.add(j)
            elif level > 45:
                raise AssertionError("Ambiguous rendered marker bars.")
        digit, = [k for k, v in _DIGITS.items() if v == on]
        decoded += digit
    return decoded


def _fixed_voice(native_take, destination):
    # Only privately authored synthetic test data. Never discard speech.
    with wave.open(str(native_take), "rb") as stream:
        assert (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(),
                stream.getcomptype()) == (1, 2, 16000, "NONE")
        samples = stream.getnframes()
        assert 0 < samples < _FIXED_NATIVE_SAMPLES
        pcm = stream.readframes(samples)
    assert len(pcm) == 2 * samples
    with wave.open(str(destination), "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(pcm + bytes(2 * (_FIXED_NATIVE_SAMPLES - samples)))
    measured = probe_audio(destination)
    assert measured["sample_count"] == _FIXED_NATIVE_SAMPLES and measured["nonzero_samples"]
    return measured


def _authored_handlers(digits, native_take, utterance, emission):
    handlers = offline_handlers()
    original_video = handlers["video"]

    def visual(context, destination):
        shot = context.node.request["shot"]
        if shot["id"] != "shot_0":
            return original_video(context, destination)
        # Same fixed approved ordinary fixture profile; no overlays or media from user inputs.
        assert shot["generation"]["duration_frames"] == 270
        runner = ToolRunner()
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", "2", "-filter_threads", "1",
            "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=30:duration=9",
            "-an", "-vf", _digit_filter(digits), "-frames:v", "270", "-c:v", "libx264",
            "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv420p", str(destination)],
            cwd=destination.parent, timeout=35)
        output = probe_video(destination, runner=runner)
        assert (output["frame_count"], output["fps_num"], output["fps_den"]) == (270, 30, 1)
        return output

    def audio(context, destination):
        planned = context.node.request
        assert context.node.asset_id == "voice" and planned["audio"]["text"] == _TRUE
        result = _fixed_voice(native_take, destination)
        emission["nascent_source_sha256"] = sha256_file(destination)
        emission["authored_utterance_sha256"] = sha256(utterance.encode()).hexdigest()
        # Deliberate fixture-only injected expected caption/alignment metadata:
        # actual wrong speech must not inherit factual authority from this cue.
        # Both variants present the same bounded intended-caption contract to
        # the ordinary compiler regardless of the private authored WAV inputs.
        result.update(voice=planned["voice"], raw_pcm=True, normalization_applied=False,
            provenance="synthetic_offline", alignment={
                "schema_version": "cutline.alignment.v1",
                "method": "offline-flite-measured-utterances-v1",
                "precision": "utterance_window", "word_precision": False,
                "status": "measured_windows", "transcript_sha256": sha256(_TRUE.encode()).hexdigest(),
                "join_pause_samples": 3200,
                "cues": [{"text": _TRUE, "start_sample": 0, "end_sample": _FIXED_NATIVE_SAMPLES}],
            })
        return result

    return {**handlers, "audio": audio, "video": visual}


def _scan_native_controls(reader, run, session, emission):
    saved = reader.session(run, session)
    binding = saved["binding"]
    assert binding["source_hashes"]["voice"] == emission["nascent_source_sha256"]
    render_pin, caption_pin, timeline_pin = (binding["artifacts"][k]
                                               for k in ("_render", "_captions", "_timeline"))
    render = reader.assets.path(reader.assets.get(render_pin["revision_id"]), verify=True)
    captions = reader.assets.path(reader.assets.get(caption_pin["revision_id"]), verify=True)
    timeline_path = reader.assets.path(reader.assets.get(timeline_pin["revision_id"]), verify=True)
    raw_timeline = timeline_path.read_bytes()
    assert sha256(raw_timeline).hexdigest() == timeline_pin["sha256"]
    timeline = validate_timeline(json.loads(raw_timeline))
    # Physical track IDs/hash pins necessarily differ by render; compare
    # authored plan and measured presentation schedule, not fake identical
    # raw timeline bytes. Exact restricted subset is timing/locus only.
    schedule = {"duration_frames": timeline["duration_frames"], "audio_policy": timeline["audio_policy"],
        "video": [{k: v for k, v in row.items() if k != "asset_revision_id"} for row in timeline["video"]],
        "audio": [{k: v for k, v in row.items() if k != "asset_revision_id"} for row in timeline["audio"]],
        "captions": timeline["captions"]}
    # Private immutable test files only. Raw decode not returned from reader/route.
    assert sha256_file(render) == render_pin["sha256"]
    raw_caption = captions.read_bytes()
    assert sha256(raw_caption).hexdigest() == caption_pin["sha256"]
    flattened = b" ".join(raw_caption.split())
    assert _TRUE.encode() in flattened and _FALSE.encode() not in flattened
    w, h, x, y = _CROP
    common = ["-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "1", "-xerror",
        "-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0",
        "-use_absolute_path", "0", "-i", str(render)]
    runner = ToolRunner()
    pixels = runner.run("ffmpeg", [
        *common, "-map", "0:v:0", "-an", "-vf",
        f"select=eq(n\\,{_MARKER_FRAME}),crop={w}:{h}:{x}:{y},format=gray",
        "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        cwd=render.parent, timeout=35, output_limit=65536)
    # The container stream's declared origin is checked independently. This
    # still isn't normal-speed listening or proof from declared metadata alone.
    speech_probe = runner.run("ffprobe", ["-v", "error", "-protocol_whitelist", "file,pipe",
        "-select_streams", "a:0", "-show_entries", "stream=time_base,start_pts,sample_rate,channels",
        "-of", "json", str(render)], cwd=render.parent, timeout=10, output_limit=16384)
    stream, = json.loads(speech_probe)["streams"]
    assert (stream["time_base"], stream["start_pts"], stream["sample_rate"], stream["channels"]) == ("1/48000", 0, "48000", 2)
    # One actual 4-second canonical decoder window. Exact content pinned.
    # Whole playback and perceived words are outside the machine observation.
    last_sample = 4 * 48000
    pcm = runner.run("ffmpeg", [
        *common, "-map", "0:a:0", "-vn", "-af", f"atrim=start_sample=0:end_sample={last_sample}",
        "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", "-f", "s16le", "-"],
        cwd=render.parent, timeout=35, output_limit=786432)
    assert len(pcm) == last_sample * 4 and any(pcm)
    # Strict matched A/B and A/C full decoded stream content. FFmpeg streamhash
    # ignores timestamps, so separate renderer/time-base checks remain required.
    full = runner.run("ffmpeg", [*common, "-map", "0:v:0", "-map", "0:a:0", "-c:v", "rawvideo",
        "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-ac", "2", "-ar", "48000",
        "-f", "streamhash", "-hash", "sha256", "-"], cwd=render.parent, timeout=75, output_limit=4096)
    match = re.fullmatch(rb"0,v,SHA256=([0-9a-f]{64})\n1,a,SHA256=([0-9a-f]{64})\n", full)
    assert match and sha256_file(render) == render_pin["sha256"]
    entire_video, entire_audio = (part.decode("ascii") for part in match.groups())
    return {"actual_marker": _decode_number(pixels), "frame_sha": sha256(pixels).hexdigest(),
            "pcm_sha": sha256(pcm).hexdigest(), "pcm_samples": last_sample,
            "complete_video_sha": entire_video, "complete_audio_sha": entire_audio,
            "caption_sha": caption_pin["sha256"], "schedule_sha": digest_json(schedule),
            "manifest_sha": binding["manifest_sha256"],
            "authored_utterance_sha": emission["authored_utterance_sha256"]}


def _sealed_deck(retention, target, scan):
    correct = sha256(_TRUE.encode()).hexdigest()
    visual = Locus("marker-pixels", "marker-crossing", "on_screen_text",
                   (_MARKER_FRAME, _MARKER_FRAME + 1), None, scan["frame_sha"],
                   digest_json({"authored_marker": scan["actual_marker"]}),
                   "declared_and_observed", "assertion")
    speech = Locus("authored-voice", "marker-crossing", "speech", (0, 120),
                   (0, scan["pcm_samples"]), scan["pcm_sha"], scan["authored_utterance_sha"],
                   "declared_and_observed", "assertion")
    # Complete inventory flag identifies this closed two-locus TEST oracle,
    # NOT whole real playback or independent speech/OCR provenance.
    controls = ((visual, scan["actual_marker"] == "24"), (speech, scan["authored_utterance_sha"] == correct))
    rows = tuple(VerifiedComparison(target, "", locus, _ARCHIVE, _COMPARE, COMPARISON,
                  "supported" if matched else "contradicted",
                  digest_json({"basis": "authored Test oracle; not human speech or factual signoff", "matched": matched,
                               "full_decoded_audio": scan["complete_audio_sha"],
                               "full_decoded_video": scan["complete_video_sha"]}))
                 for locus, matched in controls)
    pin = _inventory_digest(target, _METHOD, _SCANNER, True, (visual, speech), (_ARCHIVE,), rows)
    census = CurrentCensus(target, pin, _METHOD, _SCANNER, True, (visual, speech))
    return Deck(retention, census, tuple(replace(row, inventory_pin=pin) for row in rows), (_ARCHIVE,))


def _registry_record(deck, epoch, sources):
    return Enrollment(epoch, digest_json(asdict(deck)), _SCANNER, _METHOD, _COMPARE, sources, deck)


class _RevocationClock:
    """Fixture-owned fake epoch, entirely separate from Review expiry and runtime time."""
    def __init__(self, deck):
        self.record = _registry_record(deck, 1, (_ARCHIVE,))
        self.reads = 0
        self.after_first = None

    def revoke_to(self, *sources):
        self.record = replace(self.record, generation=self.record.generation + 1, current_sources=tuple(sources))

    def __call__(self):
        current = self.record
        self.reads += 1
        if self.reads == 1 and self.after_first is not None:
            self.after_first()
        return current


_PROJECTION = "/api/v3/__fixture/private-factual-typed"
_CAPTION_SCOPE = "/api/v3/__fixture/private-caption-scope"


def _fixture_wsgi(scope_companion, lookup):
    """One fixed warm fixture GET; no app attach, dynamic selection or outside route."""
    def scope_verified(env):
        flags = []
        body = b"".join(scope_companion({**env, "PATH_INFO": _CAPTION_SCOPE, "QUERY_STRING": ""},
            lambda status, headers: flags.extend((status, dict(headers)))))
        return (len(flags) == 2 and flags[0] == "200 OK"
                and flags[1].get("X-Cutline-Review-Scope") == "owner/default"
                and json.loads(body) == {"version": 1, "scope": "owner/default"})

    def send(start, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode()
        start(status, [("Content-Type", "application/json"), ("Content-Length", str(len(body))),
                       ("Cache-Control", "private, no-store"), ("X-Content-Type-Options", "nosniff"),
                       ("Referrer-Policy", "no-referrer")])
        return [body]

    def app(env, start):
        if env.get("PATH_INFO") != _PROJECTION or env.get("QUERY_STRING") or env.get("CONTENT_LENGTH") not in ("", "0"):
            return send(start, "404 Not Found", {"finding": "unavailable"})
        if env.get("REQUEST_METHOD") != "GET":
            return send(start, "405 Method Not Allowed", {"finding": "unavailable"})
        try:
            if not scope_verified(env):
                return send(start, "404 Not Found", {"finding": "unavailable"})
            value = lookup()
            if not scope_verified(env):
                return send(start, "404 Not Found", {"finding": "unavailable"})
        except (ValueError, TypeError, OSError):
            return send(start, "404 Not Found", {"finding": "unavailable"})
        finding = "inconclusive" if value is None else value.status
        return send(start, "200 OK", {"finding": finding, "basis": "authored_fixture_oracle_only",
                    "human_acceptance": False, "quality_accepted": False, "production_qualified": False})
    return app


@unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "prlimit")), "Native fixture tools")
class FactualReaderIntegrationTests(bridge.BridgeFixture, unittest.TestCase):
    setUp = native.FactualDiagnosticReadTests.setUp
    _rows = staticmethod(native.FactualDiagnosticReadTests._rows)

    def _prepare(self, key, digits, speech):
        trace = {}
        raw_voice = Path(self.temp.name) / ("factual-" + key + ".wav")
        synthesize_offline(speech, raw_voice)
        manifest = fixture_manifest(2, speech_metadata={"sample_count": _FIXED_NATIVE_SAMPLES, "sample_rate": 16000})
        manifest["audio"][0]["text"] = _TRUE
        self.brief = {**self.brief, "brief": "Compare one retained marker statement in picture and sound.",
                      "genre": "engineering explainer", "audience": "Local validation",
                      "factual_mode": "nonfiction", "narration": "english",
                      "duration_policy": dict(manifest["duration_policy"])}
        self.sources = [{"id": "bench", "title": "Private caller mirror, not factual authority",
                         "text": _TRUE, "url": "https://example.com/unverified-bench"}]
        journal = self.bridge.journal
        context = journal.create_context({"request_id": "ctx-" + key, "sources": self.sources})
        candidate = {"response_version": self.case["candidate"]["response_version"], "manifest": manifest,
                     "claims": [{"id": _CLAIM, "statement": _TRUE, "basis": "supported_claim",
                                 "source_ids": ["bench"], "event_ids": ["event_0"]}]}
        job = journal.create_job(self.payload(context=context, request="job-" + key, responses=[canonical(candidate)]))
        self.assertEqual(journal.execute(job["job_id"])["state"], "valid_draft")
        plan = self.bridge.prepare(job["job_id"], self.confirmation("preview-" + key))
        run = self.bridge.admit(plan["plan_id"], self.confirmation("run-" + key))["id"]
        Worker(self.reader.store, handlers=_authored_handlers(digits, raw_voice, speech, trace)).run_until_idle(run)
        self.assertEqual(self.reader.store.get_run(run)["state"], "review")
        session = self.reader.create_session(run, {"request_id": "inspect-" + key})["session_id"]
        scan = _scan_native_controls(self.reader, run, session, trace)
        with self.reader.store.tx(False, share_reads=True) as cx:
            retention, target, claims = _identity_and_current(self.reader, self.bridge, run, session, cx)
        self.assertEqual(claims, (_CLAIM,))
        return run, session, scan, _sealed_deck(retention, target, scan)

    def test_stock_sealed_media_and_trusted_fixture_comparison_stay_read_only(self):
        good = self._prepare("factual-good", "24", _TRUE)
        wrong_visual = self._prepare("factual-visual", "42", _TRUE)
        wrong_voice = self._prepare("factual-audio", "24", _FALSE)
        self.assertEqual([r[2]["actual_marker"] for r in (good, wrong_visual, wrong_voice)], ["24", "42", "24"])
        self.assertEqual(good[2]["pcm_sha"], wrong_visual[2]["pcm_sha"])
        self.assertNotEqual(good[2]["pcm_sha"], wrong_voice[2]["pcm_sha"])
        self.assertEqual(good[2]["frame_sha"], wrong_voice[2]["frame_sha"])
        self.assertNotEqual(good[2]["frame_sha"], wrong_visual[2]["frame_sha"])
        self.assertEqual(good[2]["complete_audio_sha"], wrong_visual[2]["complete_audio_sha"])
        self.assertNotEqual(good[2]["complete_audio_sha"], wrong_voice[2]["complete_audio_sha"])
        self.assertEqual(good[2]["complete_video_sha"], wrong_voice[2]["complete_video_sha"])
        self.assertNotEqual(good[2]["complete_video_sha"], wrong_visual[2]["complete_video_sha"])
        self.assertEqual(len({r[3].census.target.render_sha256 for r in (good, wrong_visual, wrong_voice)}), 3)
        for key in ("manifest_sha", "schedule_sha", "caption_sha"):
            self.assertEqual(len({r[2][key] for r in (good, wrong_visual, wrong_voice)}), 1, key)
        run, session, _, deck = good
        historical = self.reader.submit(run, session, {"request_id": "legacy-review-history",
                           "dimensions": None, "attestation": RATING_ATTESTATION})
        other = self.studio.tenants.workspaces(None).create("Fixture scope control")
        before = self._rows(self.reader)
        legacy_tx = self.legacy.tx
        scope_companion = make_companion(self.studio, self.capability, self.reader, self.bridge,
            run=run, session=session, claims=(_CLAIM,),
            javascript=(Path(__file__).with_name("factual-caption-companion.cjs")).read_bytes())

        def readonly(write=True, *args, **kwargs):
            self.assertIs(write, False)
            return legacy_tx(False, *args, **kwargs)

        def read(item, registry):
            return read_private_factual_projection(self.capability, self.reader, self.bridge,
                 item[0], item[1], trusted_registry=registry)

        def status(value, expected, evidence):
            self.assertIsNotNone(value)
            self.assertEqual(value.status, expected)
            self.assertEqual([item.source_status for item in value.evidence], evidence)
            self.assertTrue(value.research_fixture_only)
            self.assertFalse(value.quality_accepted or value.human_acceptance or value.production_qualified)

        with patch.object(self.legacy, "tx", side_effect=readonly):
            status(read(good, _RevocationClock(deck)), "supported", ["pass", "pass"])
            status(read(wrong_visual, _RevocationClock(wrong_visual[3])), "contradicted", ["pass", "fail"])
            status(read(wrong_voice, _RevocationClock(wrong_voice[3])), "contradicted", ["fail", "pass"])
            withheld = _RevocationClock(deck)
            withheld.revoke_to()
            status(read(good, withheld), "inconclusive", ["inconclusive", "inconclusive"])
            rotated = _RevocationClock(deck)
            rotated.revoke_to(replace(_ARCHIVE, revision="bench-2", document_sha256="0" * 64))
            status(read(good, rotated), "inconclusive", ["inconclusive", "inconclusive"])
            racing = _RevocationClock(deck)
            racing.after_first = racing.revoke_to
            self.assertIsNone(read(good, racing))
            exact = _registry_record(deck, 1, (_ARCHIVE,))
            odd_snapshot = iter((exact, object()))
            self.assertIsNone(read(good, lambda: next(odd_snapshot)))
            # Even a correctly re-sealed internally authored package may not
            # omit a real declared modality, or introduce a second declared ID.
            for alternative in ((deck.census.loci[1],),
                                (replace(deck.census.loci[0], claim_id="absent-from-stock-plan"), deck.census.loci[1])):
                new_rows = tuple(row for row in deck.comparisons if row.locus in alternative)
                pin = _inventory_digest(deck.census.target, deck.census.observation_method,
                    deck.census.observation_authority, True, alternative, deck.sources, new_rows)
                repl = replace(deck, census=replace(deck.census, archival_inventory_pin=pin, loci=alternative),
                               comparisons=tuple(replace(row, inventory_pin=pin) for row in new_rows))
                self.assertIsNone(read(good, _RevocationClock(repl)))
            lens = replace(deck.census.loci[0], observed_assertion_sha256="0" * 64)
            altered_deck = replace(deck, census=replace(deck.census, loci=(lens, deck.census.loci[1])))
            # Recomputing the outer hash cannot bless a different interior assertion under the old inventory.
            self.assertIsNone(read(good, _RevocationClock(altered_deck)))
            def unavailable():
                raise RuntimeError("The pinned fixture authority is unavailable.")
            self.assertIsNone(read(good, unavailable))
            self.assertIsNone(read(wrong_visual, _RevocationClock(deck)))
            stale = _RevocationClock(deck)
            stale.record = replace(stale.record, expected_deck_sha256="0" * 64)
            self.assertIsNone(read(good, stale))
            self.assertIsNone(read(good, lambda: None))
            self.assertIsNone(read_private_factual_projection(None, self.reader, self.bridge, run,
                              session, trusted_registry=lambda: self.fail("Unavailable fixture must not consult trust.")))
            route = _fixture_wsgi(scope_companion, lambda: read(good, _RevocationClock(deck)))
            def probe(**overrides):
                env = {"PATH_INFO": _PROJECTION, "REQUEST_METHOD": "GET", "QUERY_STRING": "", "CONTENT_LENGTH": "0",
                       "HTTP_AUTHORIZATION": self.auth, "HTTP_COOKIE": "", "HTTP_X_CUTLINE_WORKSPACE": "default",
                       "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default", "HTTP_HOST": "localhost",
                       "wsgi.url_scheme": "http", "wsgi.input": BytesIO()}
                flags = []
                payload = b"".join(route({**env, **overrides}, lambda stat, headers: flags.extend((stat, dict(headers)))))
                return flags, payload
            header, payload = probe()
            self.assertEqual(header[0], "200 OK")
            self.assertEqual(header[1]["Cache-Control"], "private, no-store")
            self.assertEqual(json.loads(payload)["finding"], "supported")
            self.assertFalse(json.loads(payload)["human_acceptance"])
            self.assertNotIn(_TRUE.encode(), payload)
            self.assertNotIn(deck.census.target.render_sha256.encode(), payload)
            self.assertEqual(probe(HTTP_AUTHORIZATION="")[0][0], "404 Not Found")
            self.assertEqual(probe(HTTP_COOKIE="reelfurnace-workspace=" + other)[0][0], "404 Not Found")
            self.assertEqual(probe(QUERY_STRING="source=caller-supplied")[0][0], "404 Not Found")
            self.assertEqual(probe(REQUEST_METHOD="POST")[0][0], "405 Method Not Allowed")
            self.assertEqual(self.reader.session(run, session)["review"], historical["review"])
        self.assertFalse(historical["quality_accepted"])
        self.assertEqual(self._rows(self.reader), before)
