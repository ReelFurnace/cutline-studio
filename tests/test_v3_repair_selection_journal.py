from dataclasses import replace
import unittest

from cutline.v3.continuity import ContinuityError
from cutline.v3.continuity_review_projection import HistoricalReviewPin, SelectedRepairReview
from cutline.v3.execution import TrustedScope, digest_json
from cutline.v3.repair_selection_journal import (
    EMPTY_SELECTION_VERSION,
    RepairSelectionKey,
    RepairSelectionVersion,
    event_document,
    prepare_clear,
    prepare_select,
    verify_successor,
)


class RepairSelectionJournalTests(unittest.TestCase):
    def setUp(self):
        self.key = RepairSelectionKey(TrustedScope("owner", "workspace_a"),
                                      "reviewer_" + "1" * 64, "repair_edit_" + "1" * 32)
        self.prior = HistoricalReviewPin("00000000-0000-0000-0000-000000000001",
                                        "review_session_" + "2" * 32, "review_" + "3" * 32,
                                        "4" * 64, "5" * 64, "asset_" + "6" * 32, "7" * 64)
        self.selection = SelectedRepairReview("asset_" + "8" * 32, "9" * 64,
                                              "asset_" + "a" * 32, "asset_" + "b" * 32, self.prior)

    def select(self, head=None, *, selected=None):
        return prepare_select(self.key, head=head,
                              expected=EMPTY_SELECTION_VERSION if head is None else head.version,
                              selected=self.selection if selected is None else selected)

    def test_explicit_pins_and_detached_canonical_event(self):
        event = self.select()
        self.assertEqual(verify_successor(self.key, head=None, event=event), event.version)
        doc = event_document(event)
        self.assertEqual(doc["action"], "select")
        self.assertEqual(doc["selected"]["previous"]["export_sha256"], self.prior.export_sha256)
        self.assertEqual(doc.pop("event_sha256"), digest_json(doc))
        doc["selected"]["previous"]["export_sha256"] = "0" * 64
        self.assertEqual(event_document(event)["selected"]["previous"]["export_sha256"], self.prior.export_sha256)

    def test_run_and_session_do_not_collapse_with_same_export(self):
        different_run = replace(self.prior, run_id="00000000-0000-0000-0000-000000000002",
                                binding_sha256="0" * 64)
        other_run = self.select(selected=replace(self.selection, previous=different_run))
        different_session = replace(self.prior, session_id="review_session_" + "b" * 32,
                                    decision_id="review_" + "c" * 32)
        other_session = self.select(selected=replace(self.selection, previous=different_session))
        self.assertEqual(len({self.select().version, other_run.version, other_session.version}), 3)

    def test_clear_and_reselect_preserve_visited_generations(self):
        selected = self.select()
        cleared = prepare_clear(self.key, head=selected, expected=selected.version)
        reselected = self.select(cleared)
        self.assertEqual(event_document(cleared)["action"], "clear")
        self.assertIsNone(cleared.selected)
        self.assertEqual(reselected.selected, selected.selected)
        self.assertEqual((selected.version.generation, cleared.version.generation, reselected.version.generation),
                         (1, 2, 3))
        self.assertEqual(reselected.previous, cleared.version)
        with self.assertRaises(ContinuityError) as error:
            prepare_clear(self.key, head=reselected, expected=selected.version)
        self.assertEqual(error.exception.code, "REPAIR_SELECTION_STALE")
        with self.assertRaises(ContinuityError) as error:
            verify_successor(self.key, head=selected, event=selected)
        self.assertEqual(error.exception.code, "REPAIR_SELECTION_STALE")

    def test_independent_proposals_cannot_both_follow_the_same_head(self):
        selected = self.select()
        cleared = prepare_clear(self.key, head=None, expected=EMPTY_SELECTION_VERSION)
        self.assertNotEqual(selected.version, cleared.version)
        with self.assertRaises(ContinuityError) as error:
            verify_successor(self.key, head=selected, event=cleared)
        self.assertEqual(error.exception.code, "REPAIR_SELECTION_STALE")

    def test_rejects_cross_scope_owner_edit_and_modified_event(self):
        selected = self.select()
        for other in (
            replace(self.key, scope=TrustedScope("owner", "workspace_b")),
            replace(self.key, scope=TrustedScope("another_owner", "workspace_a")),
            replace(self.key, principal_id="reviewer_" + "0" * 64),
            replace(self.key, edit_id="repair_edit_" + "0" * 32),
        ):
            with self.subTest(key=other), self.assertRaises(ContinuityError) as error:
                prepare_clear(other, head=selected, expected=selected.version)
            self.assertEqual(error.exception.code, "REPAIR_SELECTION_SCOPE")
            with self.assertRaises(ContinuityError) as error:
                verify_successor(other, head=None, event=selected)
            self.assertEqual(error.exception.code, "REPAIR_SELECTION_SCOPE")
        changed = replace(selected, selected=replace(self.selection, repair_set_digest="0" * 64))
        with self.assertRaises(ContinuityError):
            event_document(changed)
        with self.assertRaises(ContinuityError):
            prepare_clear(self.key, head=None, expected=RepairSelectionVersion(False, None))

    def test_same_generation_is_not_proof_of_same_head(self):
        selected = self.select()
        cleared = prepare_clear(self.key, head=None, expected=EMPTY_SELECTION_VERSION)
        self.assertEqual(selected.version.generation, cleared.version.generation)
        self.assertNotEqual(selected.version.event_sha256, cleared.version.event_sha256)
        successor = self.select(cleared)
        self.assertEqual(verify_successor(self.key, head=cleared, event=successor), successor.version)
        with self.assertRaises(ContinuityError) as error:
            verify_successor(self.key, head=selected, event=successor)
        self.assertEqual(error.exception.code, "REPAIR_SELECTION_STALE")
        with self.assertRaises(ContinuityError) as error:
            prepare_clear(self.key, head=selected, expected=cleared.version)
        self.assertEqual(error.exception.code, "REPAIR_SELECTION_STALE")

    def test_rejects_nonprimitive_scope_components_before_equality_or_encoding(self):
        class NonPrimitiveIdentity(str):
            def __eq__(self, other):
                raise AssertionError("selection must not compare a nonprimitive identity")

            def encode(self, *args, **kwargs):
                raise AssertionError("selection must not encode a nonprimitive identity")

        for scope in (TrustedScope(NonPrimitiveIdentity("owner"), "workspace_a"),
                      TrustedScope("owner", NonPrimitiveIdentity("workspace_a"))):
            key = replace(self.key, scope=scope)
            with self.assertRaises(ContinuityError) as error:
                prepare_select(key, head=None, expected=EMPTY_SELECTION_VERSION, selected=self.selection)
            self.assertEqual(error.exception.code, "REPAIR_SELECTION_INVALID")
            with self.assertRaises(ContinuityError) as error:
                prepare_clear(self.key, head=replace(self.select(), key=key),
                              expected=self.select().version)
            self.assertEqual(error.exception.code, "REPAIR_SELECTION_INVALID")

    def test_rejects_unpinned_review(self):
        invalid = replace(self.selection, previous=replace(self.prior, export_sha256=""))
        with self.assertRaises(ContinuityError):
            self.select(selected=invalid)
