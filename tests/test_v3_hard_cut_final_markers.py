"""Synthetic byte examples for the #87 hard-cut marker observer. No media I/O."""
from dataclasses import replace
import hashlib
import unittest

from cutline.v3.hard_cut_final_evidence import BoundaryMarker
from cutline.v3.hard_cut_final_markers import (
    CandidateMarkerCrops, SyntheticMarkerSource, SyntheticSourceCalibration, classify_private_boundary_crops,
)
from cutline.v3.hard_cut_normalized_evidence import SealedIntermediate
from cutline.v3.media_probe import MediaError


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _paint(code):
    # Author four-by-four bright/dark cells, not an expected slot ordinal.
    data = bytearray(256)
    bright_cells = {0, 2, 3, 6 + code, *[11 + n for n in range(5) if n != code]}
    for cell in bright_cells:
        row, col = divmod(cell, 4)
        for y in range(row * 4, row * 4 + 4):
            start = y * 16 + col * 4
            data[start:start + 4] = bytes([232]) * 4
    return bytes(data)


class PrivateBoundaryCropsTests(unittest.TestCase):
    def setUp(self):
        self.lengths = (149, 1, 300)
        self.pts = tuple(n * 512 for n in (0, 148, 149, 150, 449))
        self.seal = SealedIntermediate("candidate.mp4", "4" * 64, 2222)
        self.pins = tuple(SyntheticMarkerSource("asset_" + s * 32, s * 64, 1111, "synthetic_offline")
                          for s in ("a", "b", "c"))
        self.codes = (4, 0, 2)  # Intentionally not equal to their slot ordinal.
        self.references = tuple(self.calibration(self.pins[i], self.codes[i]) for i in (1, 2, 0))
        self.tiles = tuple(_paint(i) for i in (4, 4, 0, 2, 2))

    def calibration(self, pin, code):
        pixels = _paint(code)
        return SyntheticSourceCalibration(pin, pin, _sha(pixels), pixels)

    def batch(self, *, pts=None, tiles=None):
        pixels = b"".join(self.tiles if tiles is None else tiles)
        return CandidateMarkerCrops(self.seal, self.seal, self.pts if pts is None else pts, _sha(pixels), pixels)

    def classify(self, observed=None, *, pins=None, refs=None, limit=2560):
        return classify_private_boundary_crops(self.lengths, self.pins if pins is None else pins,
                    self.references if refs is None else refs, self.batch() if observed is None else observed,
                    crop_limit_bytes=limit)

    def assert_code(self, code, *args, **kwargs):
        with self.assertRaises(MediaError) as error:
            self.classify(*args, **kwargs)
        self.assertEqual(error.exception.code, code)

    def test_independent_pins_decode_marker_order_and_single_frame_once(self):
        actual = self.classify()
        self.assertEqual(actual.status, "classified")
        self.assertEqual(actual.samples, tuple(BoundaryMarker(t, slot)
                         for t, slot in zip(self.pts, (0, 0, 1, 2, 2), strict=True)))
        self.assertEqual((actual.candidate_sha256, actual.candidate_bytes), (self.seal.sha256, self.seal.size_bytes))
        self.assertEqual((actual.missing_ticks, actual.unknown_ticks, actual.wrong_ticks), ((), (), ()))
        self.assertFalse(hasattr(actual, "subject"))

    def test_known_wrong_neighbor_reaches_comparator_as_observed_ordinal(self):
        changed = self.tiles[:2] + (_paint(2),) + self.tiles[3:]
        facts = self.classify(self.batch(tiles=changed))
        self.assertEqual(facts.status, "wrong_known_marker")
        self.assertEqual(facts.samples[2], BoundaryMarker(self.pts[2], 2))
        self.assertEqual(facts.wrong_ticks, (self.pts[2],))

    def test_ambiguous_unregistered_and_missing_crops_do_not_copy_expected_slots(self):
        marginal = bytearray(_paint(4))
        marginal[17] = 128  # One inner sample in a sentinel cell is not reliable.
        mixed = self.batch(pts=self.pts[:-1], tiles=(bytes(marginal), _paint(1), *self.tiles[2:4]))
        actual = self.classify(mixed)
        self.assertEqual(actual.status, "unavailable")
        self.assertEqual(actual.unknown_ticks, self.pts[:2])  # Marginal and subtly valid but unregistered.
        self.assertEqual(actual.missing_ticks, self.pts[-1:])
        self.assertEqual(actual.wrong_ticks, ())
        self.assertNotIn(self.pts[0], tuple(row.presentation_tick for row in actual.samples))

        mixed = self.batch(pts=self.pts[:-1], tiles=(bytes(marginal), _paint(2), *self.tiles[2:4]))
        actual = self.classify(mixed)
        self.assertEqual(actual.status, "wrong_known_marker")
        self.assertEqual(actual.unknown_ticks, self.pts[:1])
        self.assertEqual(actual.missing_ticks, self.pts[-1:])
        self.assertEqual(actual.wrong_ticks, self.pts[1:2])

    def test_source_identity_and_marker_uniqueness_are_both_required(self):
        reference = self.references[0]
        bad = replace(reference, before=replace(reference.before, sha256="d" * 64))
        self.assert_code("FINAL_MARKER_CALIBRATION", refs=(bad, *self.references[1:]))
        borrowed = replace(reference.before, revision_id="asset_" + "e" * 32)
        self.assert_code("FINAL_MARKER_CALIBRATION",
                         refs=(self.calibration(borrowed, 0), *self.references[1:]))
        self.assert_code("FINAL_MARKER_CALIBRATION",
                         refs=(self.calibration(reference.before, 2), *self.references[1:]))
        self.assert_code("FINAL_MARKER_CALIBRATION",
                         pins=(self.pins[0], self.pins[0], self.pins[2]))
        self.assert_code("FINAL_MARKER_CALIBRATION",
                         pins=(self.pins[0], replace(self.pins[1], sha256=self.pins[0].sha256), self.pins[2]))

    def test_true_crop_extent_clock_and_independent_hashes_are_required(self):
        batch = self.batch()
        changed = bytes([batch.pixels[0] ^ 1]) + batch.pixels[1:]
        self.assert_code("FINAL_MARKER_CROP_BINDING", replace(batch, pixels=changed))
        self.assert_code("FINAL_MARKER_CANDIDATE", replace(batch, after=replace(self.seal, sha256="9" * 64)))
        self.assert_code("FINAL_MARKER_CROP_SIZE", replace(batch, pixels=batch.pixels[:-1]))
        self.assert_code("FINAL_MARKER_CROP_SIZE", batch, limit=len(batch.pixels)-1)
        self.assert_code("FINAL_MARKER_PTS", replace(batch, pts=(False, *self.pts[1:])))
        self.assert_code("FINAL_MARKER_PTS", replace(batch, pts=(0, 512, *self.pts[2:])))
        self.assert_code("FINAL_MARKER_PTS", replace(batch, pts=(0, 0, *self.pts[2:])))
        self.assert_code("FINAL_MARKER_PTS", replace(batch, pts=tuple(reversed(self.pts))))

    def test_malformed_alias_does_not_evaluate_caller_equality(self):
        class Trap(str):
            def __eq__(self, other):
                raise AssertionError("malformed aliases cannot run equality")

            def __ne__(self, other):
                raise AssertionError("malformed aliases cannot run inequality")

        self.assert_code("FINAL_MARKER_CANDIDATE",
                         replace(self.batch(), before=replace(self.seal, alias=Trap("candidate.mp4"))))
