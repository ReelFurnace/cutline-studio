"""Reference planning against real scoped assets; no provider calls or purchases."""
import binascii
import copy
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zlib

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.continuity import ContinuityError, ContinuityService, ReviewPrincipal
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.manifest import parse_and_validate_manifest
from cutline.v3.provider_adapters import ProviderIdentity
from cutline.v3.registry import documented_profiles
from cutline.v3.store import V3Store
from tools.v3_render_fixture import fixture_manifest


def png_bytes(color, width=8, height=8):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", binascii.crc32(kind + data) & 0xffffffff)
    raw = (b"\0" + bytes(color) * width) * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def entity_records():
    return [
        {"id": "alice", "kind": "character", "identity": {"role": "protagonist", "hair": "dark curls"},
         "reference_requirement": "required", "states": {
             "red_with_cup": {"wardrobe": "red coat", "age": "adult", "holds": "cup"},
             "red_empty": {"wardrobe": "red coat", "age": "adult", "holds": "none"},
             "elder_blue": {"wardrobe": "blue coat", "age": "elder", "holds": "none"}}},
        {"id": "bob", "kind": "character", "identity": {"role": "friend", "hair": "silver braid"},
         "reference_requirement": "required", "states": {
             "blue_empty": {"wardrobe": "blue jacket", "age": "adult", "holds": "none"},
             "blue_with_cup": {"wardrobe": "blue jacket", "age": "adult", "holds": "cup"}}},
        {"id": "cup", "kind": "prop", "identity": {"shape": "striped ceramic cup"},
         "reference_requirement": "required", "states": {"alice_holds": {"holder": "alice"}, "bob_holds": {"holder": "bob"}}},
        {"id": "station", "kind": "location", "identity": {"architecture": "stone train station"},
         "reference_requirement": "optional", "states": {"morning": {"light": "morning"}}},
        {"id": "forest", "kind": "location", "identity": {"landscape": "pine forest"},
         "reference_requirement": "optional", "states": {"day": {"light": "daylight"}}},
    ]


def story():
    draft = fixture_manifest(7)
    draft["entities"] = [{"id": item["id"], "description": next(iter(item["identity"].values()))}
                         for item in entity_records()]

    def state(entity, start, end=None, reason=None):
        return {"entity_id": entity, "start_state": start, "end_state": end or start, "change_reason": reason}

    shot_states = [
        [state("alice", "red_with_cup"), state("cup", "alice_holds")],
        [state("station", "morning")],
        [state("bob", "blue_empty")],
        [state("alice", "red_with_cup", "red_empty", "Alice hands the cup to Bob."),
         state("bob", "blue_empty", "blue_with_cup", "Bob receives the cup."),
         state("cup", "alice_holds", "bob_holds", "The cup changes hands.")],
        [state("forest", "day")],
        [state("bob", "blue_with_cup"), state("cup", "bob_holds")],
        [state("alice", "elder_blue", reason="Years later Alice is older and wears a blue coat.")],
    ]
    coverage = [
        ("Introduce Alice and establish who holds the cup.", "A close view of adult Alice with dark curls and a red coat. She lifts a striped ceramic cup beside the station platform. One continuous moving shot."),
        ("Establish the location without borrowing a character reference.", "A wide moving view of an empty stone train station in morning light. The camera passes its arches. No characters appear."),
        ("Introduce Bob separately with empty hands.", "A close view of adult Bob with a silver braid and a blue jacket. His empty hands rest at his sides as he turns toward the platform. Alice is off screen."),
        ("Show the handoff and its resulting ownership state.", "Alice in her red coat hands the striped ceramic cup to Bob in his blue jacket. Bob takes the cup and Alice releases it, ending with empty hands. Show the complete handoff in one continuous shot."),
        ("Change geography without importing either character.", "A moving wide shot inside an empty pine forest in daylight. Wind moves the canopy. No person or cup appears."),
        ("Confirm Bob now holds the same prop.", "Bob, wearing his blue jacket with his silver braid visible, sits by the station and raises the striped ceramic cup. Alice is absent from this shot."),
        ("Return to Alice after an explicit age and costume change.", "Years later, Alice is now elderly and wears a blue coat, retaining her dark curls. She looks up at the station clock with empty hands. Her age and costume change is intentional."),
    ]
    for index, shot in enumerate(draft["shots"]):
        shot["entity_states"] = shot_states[index]
        shot["purpose"], shot["prompt"] = coverage[index]
        draft["events"][index]["description"] = coverage[index][0]
        shot["generation"]["capability_id"] = "google-omni-720p"
        shot["generation"]["mode"] = "text_to_video" if index in (1, 4) else "reference_to_video"
        shot["scene_id"] = "station_scene" if index == 1 else "forest_scene" if index == 4 else "character_scene"
    draft["scenes"] = [{"id": scene, "description": scene.replace("_", " "),
                        "event_ids": [event for shot in draft["shots"] if shot["scene_id"] == scene for event in shot["event_ids"]]}
                       for scene in ("character_scene", "station_scene", "forest_scene")]
    return draft


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.scope = TrustedScope("fixture_owner", "default")
        self.legacy = Store(self.root / "studio")
        self.store = V3Store(self.legacy, self.scope)
        self.assets = AssetStore(self.store)
        self.service = ContinuityService(self.store)
        self.principal = ReviewPrincipal(self.scope, "fixture-reviewer", "fixture-role-v1")
        self.bible = self.service.publish_bible("story_entities", entity_records(), principal=self.principal)
        self.counter = 0
        evidence = self.root / "fixture-attestation.json"
        evidence.write_text('{"schema_version":"fixture.attestation.v1","fixture_only":true}')
        self.evidence = self.assets.ingest(evidence, asset_id="fixture_attestation", kind="json",
            metadata={"schema_version": "fixture.attestation.v1"}, provenance="owned_import")
        self.approvals, self.media = {}, {}

    def image(self, name, raw=None, width=8, height=8):
        self.counter += 1
        path = self.root / (name + ".png")
        path.write_bytes(raw if raw is not None else png_bytes((self.counter % 256, 40, 90), width, height))
        return self.assets.ingest(path, asset_id=name, kind="image", metadata={"width": width, "height": height}, provenance="owned_import")

    def review(self, name, subjects, **changes):
        asset = self.image(name)
        arguments = {"principal": self.principal, "decision": "approved", "rights_basis": "owner_attested",
                     "statement": "Synthetic fixture attestation, not evidence of real-world rights.",
                     "evidence_revisions": (self.evidence.revision_id,), "subjects": subjects}
        arguments.update(changes)
        approval = self.service.review_reference(self.bible.revision_id, asset.revision_id, **arguments)
        self.media[name], self.approvals[name] = asset, approval
        return approval

    def populate(self):
        def subject(entity, state, keys):
            return {"entity_id": entity, "state_id": state, "state_keys": keys}
        self.review("alice_adult", [subject("alice", "red_with_cup", ["wardrobe", "age"])])
        self.review("alice_elder", [subject("alice", "elder_blue", ["wardrobe", "age"])])
        self.review("bob_portrait", [subject("bob", "blue_empty", ["wardrobe", "age"])])
        self.review("alice_and_cup", [subject("alice", "red_with_cup", ["wardrobe", "age", "holds"]),
                                      subject("cup", "alice_holds", ["holder"])])
        self.review("bob_and_cup", [subject("bob", "blue_with_cup", ["wardrobe", "age", "holds"]),
                                    subject("cup", "bob_holds", ["holder"])])
        self.review("both_characters", [subject("alice", "red_with_cup", ["wardrobe", "age"]),
                                        subject("bob", "blue_empty", ["wardrobe", "age"])])
        self.review("station_reference", [subject("station", "morning", ["light"])])

    def bind(self, draft=None, revisions=None):
        return self.service.bind(canonical(story() if draft is None else draft), bible_revision=self.bible.revision_id,
            approval_revisions=tuple(item.revision_id for item in self.approvals.values()) if revisions is None else revisions)

    def assertCode(self, code, function):
        with self.assertRaises(ContinuityError) as raised:
            function()
        self.assertEqual(raised.exception.code, code)

    def test_variable_shots_nonadjacent_identity_handoff_locations_and_transformation(self):
        self.populate()
        draft = story()
        bound = self.bind(draft)
        result = bound.manifest
        self.assertEqual(len(result["shots"]), 7)
        self.assertTrue(parse_and_validate_manifest(canonical(result), capabilities=documented_profiles()).valid)
        chosen = {item["shot_id"]: {row["approval_revision"] for row in item["references"] if row["included"]}
                  for item in bound.document["shots"]}
        self.assertEqual(chosen["shot_0"], {self.approvals["alice_and_cup"].revision_id})
        self.assertEqual(chosen["shot_1"], set())
        self.assertEqual(chosen["shot_2"], {self.approvals["bob_portrait"].revision_id})
        self.assertEqual(chosen["shot_4"], set())
        self.assertEqual(chosen["shot_5"], {self.approvals["bob_and_cup"].revision_id})
        self.assertEqual(chosen["shot_6"], {self.approvals["alice_elder"].revision_id})
        self.assertEqual([shot["prompt"] for shot in result["shots"]], [shot["prompt"] for shot in draft["shots"]])
        transform = bound.document["shots"][3]["entities"]
        self.assertEqual(next(item for item in transform if item["entity_id"] == "cup")["permitted_change_keys"], ["holder"])
        elder_decisions = bound.document["shots"][6]["references"]
        self.assertEqual(next(item for item in elder_decisions if item["approval_revision"] == self.approvals["alice_adult"].revision_id)["reason"],
                         "incompatible_state")
        self.assertEqual(bound.document["shots"][6]["entities"][0]["between_appearances_change_keys"], ["age", "wardrobe"])
        self.assertIs(bound.document["conditioning_executable"], False)
        self.assertIs(bound.document["dispatch_authorized"], False)

    def test_selection_is_deterministic_for_pinned_revisions_and_survives_restart(self):
        self.populate()
        first = self.bind()
        second = self.bind(revisions=tuple(reversed([item.revision_id for item in self.approvals.values()])))
        self.assertNotEqual(first.asset.revision_id, second.asset.revision_id)
        self.assertEqual(first.asset.sha256, second.asset.sha256)
        reopened = ContinuityService(V3Store(Store(self.legacy.root, require_existing=True), self.scope))
        self.assertEqual(reopened.revalidate(first.asset.revision_id).document, first.document)
        changed = first.manifest
        changed["shots"][0]["prompt"] = "caller mutation"
        self.assertNotEqual(first.manifest["shots"][0]["prompt"], "caller mutation")

    def test_withdrawal_remains_authoritative_for_every_record_enumeration_order(self):
        self.populate()
        bound = self.bind()
        old = self.approvals["alice_and_cup"]
        withdrawal = self.service.withdraw_reference(old.revision_id, principal=self.principal,
            statement="This fixture approval is withdrawn.")
        media = self.media["alice_and_cup"].revision_id
        records = {revision: self.service._load(revision, "reference")[1]
                   for revision in (old.revision_id, withdrawal.revision_id)}
        for order in (records, dict(reversed(list(records.items())))):
            with self.subTest(order=tuple(order)):
                self.assertEqual(self.service._history_head(media, order), withdrawal.revision_id)
                self.assertCode("REFERENCE_APPROVAL_SUPERSEDED", lambda: self.service.revalidate(bound.asset.revision_id))

    def test_review_ancestry_requires_one_complete_linear_chain(self):
        self.populate()
        old = self.approvals["alice_and_cup"]
        withdrawal = self.service.withdraw_reference(old.revision_id, principal=self.principal,
            statement="This fixture approval is withdrawn.")
        media = self.media["alice_and_cup"].revision_id
        first = self.service._load(old.revision_id, "reference")[1]
        last = self.service._load(withdrawal.revision_id, "reference")[1]
        variants = {
            "missing_predecessor": {withdrawal.revision_id: last},
            "detached_genesis": {old.revision_id: first, "detached": copy.deepcopy(first)},
            "fork": {old.revision_id: first, withdrawal.revision_id: last, "fork": copy.deepcopy(last)},
            "cycle": {old.revision_id: {**first, "previous_approval": withdrawal.revision_id},
                      withdrawal.revision_id: last},
            "wrong_media": {old.revision_id: {**first, "media": {**first["media"], "revision_id": "other"}}},
        }
        for name, records in variants.items():
            with self.subTest(shape=name):
                self.assertCode("REFERENCE_HISTORY_HOLD", lambda: self.service._history_head(media, records))

    def test_history_capacity_reserves_a_final_withdrawal_revision(self):
        self.populate()
        old = self.approvals["alice_and_cup"]
        _, reference = self.service._load(old.revision_id, "reference")
        media = self.media["alice_and_cup"].revision_id
        with patch("cutline.v3.continuity.MAX_REFERENCE_HISTORY", 3):
            renewed = self.service.review_reference(self.bible.revision_id, media, principal=self.principal,
                decision="approved", rights_basis="owner_attested", statement="Fixture review renewed explicitly.",
                evidence_revisions=(self.evidence.revision_id,), subjects=reference["subjects"],
                expected_previous=old.revision_id)
            self.assertCode("REFERENCE_HISTORY_LIMIT", lambda: self.service.review_reference(
                self.bible.revision_id, media, principal=self.principal, decision="approved",
                rights_basis="owner_attested", statement="No room for another positive fixture review.",
                evidence_revisions=(self.evidence.revision_id,), subjects=reference["subjects"],
                expected_previous=renewed.revision_id))
            revoked = self.service.withdraw_reference(renewed.revision_id, principal=self.principal,
                statement="The reserved final revision withdraws this fixture review.")
            self.assertEqual(self.service._latest(media), revoked.revision_id)

    def test_old_binding_policy_is_retained_and_requires_explicit_rebinding(self):
        self.populate()
        with patch("cutline.v3.continuity.POLICY", "cutline.continuity.1"):
            old = self.bind()
        old_bytes = self.assets.path(old.asset).read_bytes()
        self.assertCode("CONTINUITY_POLICY_CHANGED", lambda: self.service.revalidate(old.asset.revision_id))
        new = self.bind()
        self.assertNotEqual(new.asset.revision_id, old.asset.revision_id)
        self.assertEqual(new.document["policy"], "cutline.continuity.2")
        self.assertEqual(self.assets.path(old.asset).read_bytes(), old_bytes)

    def test_model_cannot_claim_reference_or_rights_authority(self):
        self.populate()
        draft = story()
        draft["assets"] = [{"id": "invented", "kind": "image", "revision_id": self.media["alice_adult"].revision_id,
                            "sha256": self.media["alice_adult"].sha256, "producer_id": None, "entity_ids": ["alice"]}]
        self.assertCode("MODEL_ASSET_AUTHORITY", lambda: self.bind(draft))
        draft = story()
        draft["shots"][0]["generation"]["rights_verified"] = True
        self.assertCode("INVALID_DRAFT_MANIFEST", lambda: self.bind(draft))
        self.assertCode("REVIEW_AUTHORITY", lambda: self.service.publish_bible("forged", entity_records(), principal={"verified": True}))
        wrong = ReviewPrincipal(TrustedScope("other_owner", "default"), "fixture-reviewer", "fixture-role-v1")
        self.assertCode("REVIEW_AUTHORITY", lambda: self.service.publish_bible("forged", entity_records(), principal=wrong))

    def test_cross_tenant_and_untrusted_json_records_are_unavailable(self):
        foreign = ContinuityService(V3Store(Store(self.root / "other"), TrustedScope("other_owner", "default")))
        self.assertCode("CONTINUITY_RECORD_UNAVAILABLE", lambda: foreign.bind(canonical(story()), bible_revision=self.bible.revision_id))
        self.assertCode("UNTRUSTED_CONTINUITY_RECORD", lambda: self.service.bind(canonical(story()), bible_revision=self.evidence.revision_id))

    def test_missing_rights_and_unknown_state_do_not_become_references(self):
        self.review("unverified", [{"entity_id": "alice", "state_id": "red_with_cup", "state_keys": ["wardrobe"]}],
                    decision="unverified", rights_basis="unverified")
        self.assertCode("RIGHTS_UNVERIFIED", lambda: self.bind())
        draft = story()
        draft["shots"][0]["entity_states"][0]["start_state"] = "invented_costume"
        draft["shots"][0]["entity_states"][0]["end_state"] = "invented_costume"
        draft["shots"][3]["entity_states"][0]["change_reason"] = "Declared narrative change"
        self.assertCode("UNKNOWN_ENTITY_STATE", lambda: self.bind(draft, revisions=()))

    def test_deleted_tampered_and_retyped_media_are_rejected(self):
        self.populate()
        bound = self.bind()
        asset = self.media["alice_and_cup"]
        path = self.assets.path(asset)
        raw = path.read_bytes()
        path.unlink()
        self.assertCode("REFERENCE_MEDIA_UNAVAILABLE", lambda: self.service.revalidate(bound.asset.revision_id))
        path.write_bytes(b"x" * len(raw))
        self.assertCode("REFERENCE_MEDIA_CHANGED", lambda: self.service.revalidate(bound.asset.revision_id))
        non_png = self.image("false_png", b"not an image")
        self.assertCode("REFERENCE_MEDIA_TYPE", lambda: self.service.review_reference(self.bible.revision_id, non_png.revision_id,
            principal=self.principal, decision="approved", rights_basis="owner_attested", statement="fixture",
            evidence_revisions=(self.evidence.revision_id,), subjects=[]))

    def test_approval_supersession_is_explicit_and_withdrawal_survives_missing_media(self):
        self.populate()
        bound = self.bind()
        approval = self.approvals["alice_and_cup"]
        _, document = self.service._load(approval.revision_id, "reference")
        self.assertCode("APPROVAL_CHANGED", lambda: self.service.review_reference(self.bible.revision_id,
            self.media["alice_and_cup"].revision_id, principal=self.principal, decision="approved", rights_basis="owner_attested",
            statement="Second fixture attestation", evidence_revisions=(self.evidence.revision_id,), subjects=document["subjects"]))
        self.assets.path(self.media["alice_and_cup"]).unlink()
        revoked = self.service.withdraw_reference(approval.revision_id, principal=self.principal, statement="Fixture rights withdrawn.")
        self.assertNotEqual(revoked.revision_id, approval.revision_id)
        self.assertCode("REFERENCE_APPROVAL_SUPERSEDED", lambda: self.service.revalidate(bound.asset.revision_id))
        self.assertEqual(self.service._load(approval.revision_id, "reference")[1]["decision"], "approved")

    def test_immutable_bible_versions_and_approvals_bind_exact_revision(self):
        self.populate()
        bound = self.bind()
        entities = entity_records()
        entities[0]["identity"]["hair"] = "silver curls"
        updated = self.service.publish_bible("story_entities", entities, principal=self.principal, previous_revision=self.bible.revision_id)
        self.assertEqual(self.service._load(updated.revision_id, "bible")[1]["version"], 2)
        self.assertEqual(self.service.revalidate(bound.asset.revision_id).asset.sha256, bound.asset.sha256)
        self.assertCode("REFERENCE_BIBLE_MISMATCH", lambda: self.service.bind(canonical(story()), bible_revision=updated.revision_id,
            approval_revisions=tuple(item.revision_id for item in self.approvals.values())))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"), self.store.tx() as cx:
            cx.execute("UPDATE v3_assets SET sha256=? WHERE revision_id=?", ("0" * 64, self.bible.revision_id))

    def test_reference_count_mode_and_capability_drift_hold_before_preparation(self):
        self.populate()
        profile = next(iter(documented_profiles().values()))
        limited = replace(profile, modes=tuple(replace(mode, max_references=1) if mode.mode == "reference_to_video" else mode
                                               for mode in profile.modes))
        service = ContinuityService(self.store, capabilities={limited.profile_id: limited})
        self.assertCode("REQUIRED_REFERENCE_COVERAGE", lambda: service.bind(canonical(story()), bible_revision=self.bible.revision_id,
            approval_revisions=tuple(item.revision_id for item in self.approvals.values())))
        draft = story()
        draft["shots"][0]["generation"]["mode"] = "text_to_video"
        self.assertCode("REQUIRED_REFERENCE_COVERAGE", lambda: self.bind(draft))
        draft["shots"][0]["generation"]["mode"] = "first_last_frame"
        self.assertCode("FRAME_ROLE_CONTRACT_REQUIRED", lambda: self.bind(draft))
        bound = self.bind()
        drifted = replace(profile, revision="changed-source-evidence")
        changed = ContinuityService(self.store, capabilities={drifted.profile_id: drifted})
        self.assertCode("BINDING_CHANGED", lambda: changed.revalidate(bound.asset.revision_id))

    def test_provider_prepare_preserves_text_and_holds_every_conditioned_request(self):
        self.populate()
        bound = self.bind()
        def identity(shot):
            return ProviderIdentity(self.scope, "fixture-run", "fixture-execution", "video:" + shot,
                                    "fixture-attempt", "fixture-key-version", "fixture-provider-account")
        request = self.service.prepare_provider_request(bound.asset.revision_id, shot_id="shot_1", identity=identity("shot_1"))
        self.assertEqual(request.body["input"], story()["shots"][1]["prompt"])
        self.assertIs(request.public()["dispatch_authorized"], False)
        self.assertCode("CONDITIONING_ADAPTER_UNIMPLEMENTED", lambda: self.service.prepare_provider_request(
            bound.asset.revision_id, shot_id="shot_0", identity=identity("shot_0")))
        with self.legacy.tx(False) as cx:
            self.assertEqual(sum(cx.execute("SELECT count(*) FROM " + table).fetchone()[0]
                                 for table in ("budget_records", "v3_spend_reservations", "account_suggestion_spend", "v3_runs")), 0)

    def test_media_dimensions_bytes_and_compression_are_verified(self):
        def attempt(asset):
            return self.service.review_reference(self.bible.revision_id, asset.revision_id,
                principal=self.principal, decision="approved", rights_basis="owner_attested", statement="fixture",
                evidence_revisions=(self.evidence.revision_id,), subjects=[])
        wrong = self.image("wrong_dimensions", png_bytes((0, 0, 0)), width=9, height=8)
        self.assertCode("REFERENCE_MEASUREMENTS_CHANGED", lambda: attempt(wrong))
        truncated = self.image("truncated", png_bytes((0, 0, 0))[:-5])
        self.assertCode("REFERENCE_PNG_INVALID", lambda: attempt(truncated))
        corrupt = bytearray(png_bytes((0, 0, 0)))
        corrupt[-15] ^= 1
        invalid = self.image("bad_crc", bytes(corrupt))
        self.assertCode("REFERENCE_PNG_INVALID", lambda: attempt(invalid))

    def test_malformed_drafts_fail_with_bounded_public_codes(self):
        for mutate in (lambda draft: draft.update(shots=[True]),
                       lambda draft: draft["shots"][0]["entity_states"][0].update(entity_id=[]),
                       lambda draft: draft.update(entities=[{"id": False, "description": "invalid"}]),
                       lambda draft: draft["shots"][0]["generation"].update(reference_asset_ids={})):
            draft = story()
            mutate(draft)
            self.assertCode("INVALID_DRAFT_MANIFEST", lambda: self.bind(draft, revisions=()))
        self.assertCode("INVALID_DRAFT_JSON", lambda: self.service.bind(b'{"a":1,"a":2}', bible_revision=self.bible.revision_id))

    def test_reference_authority_checks_foreign_media_and_required_evidence(self):
        foreign = AssetStore(V3Store(Store(self.root / "foreign"), TrustedScope("other_owner", "default")))
        source = self.root / "foreign.png"
        source.write_bytes(png_bytes((4, 5, 6)))
        media = foreign.ingest(source, asset_id="foreign_image", kind="image", metadata={"width": 8, "height": 8}, provenance="owned_import")
        kwargs = {"principal": self.principal, "decision": "approved", "rights_basis": "owner_attested", "statement": "fixture",
                  "evidence_revisions": (self.evidence.revision_id,), "subjects": []}
        self.assertCode("REFERENCE_MEDIA_UNAVAILABLE", lambda: self.service.review_reference(
            self.bible.revision_id, media.revision_id, **kwargs))
        local = self.image("missing_evidence")
        kwargs["evidence_revisions"] = ()
        self.assertCode("RIGHTS_EVIDENCE_REQUIRED", lambda: self.service.review_reference(self.bible.revision_id, local.revision_id, **kwargs))

    def test_busy_review_does_not_block_or_publish_a_second_binding(self):
        self.populate()
        with self.service._review_lock():
            self.assertCode("REFERENCE_REVIEW_BUSY", lambda: self.bind())
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_assets WHERE producer_node_id='continuity:binding'").fetchone()[0], 0)

    def test_withdrawn_unrelated_media_cannot_poison_a_location_only_plan(self):
        self.populate()
        draft = story()
        for shot in draft["shots"]:
            shot["entity_states"] = [{"entity_id": "forest", "start_state": "day", "end_state": "day", "change_reason": None}]
            shot["generation"]["mode"] = "text_to_video"
        bound = self.bind(draft)
        approval = self.approvals["alice_and_cup"]
        self.assets.path(self.media["alice_and_cup"]).unlink()
        self.service.withdraw_reference(approval.revision_id, principal=self.principal, statement="Fixture withdrawal.")
        current = self.service.revalidate(bound.asset.revision_id)
        self.assertEqual(current.asset.sha256, bound.asset.sha256)
        self.assertTrue(all(not shot["generation"]["reference_asset_ids"] for shot in current.manifest["shots"]))

    def test_reference_binding_accepts_two_four_and_seven_shots(self):
        portrait = self.review("alice_portrait", [{"entity_id": "alice", "state_id": "red_empty", "state_keys": ["age", "wardrobe"]}])
        for count in (2, 4, 7):
            with self.subTest(count=count):
                draft = fixture_manifest(count)
                draft["entities"] = [{"id": "alice", "description": "A recurring fictional protagonist."}]
                for shot in draft["shots"]:
                    shot["entity_states"] = [{"entity_id": "alice", "start_state": "red_empty", "end_state": "red_empty", "change_reason": None}]
                    shot["generation"].update(capability_id="google-omni-720p", mode="reference_to_video")
                bound = self.bind(draft, revisions=(portrait.revision_id,))
                self.assertEqual(len(bound.manifest["shots"]), count)
                self.assertTrue(all(len(shot["generation"]["reference_asset_ids"]) == 1 for shot in bound.manifest["shots"]))


if __name__ == "__main__":
    unittest.main()
