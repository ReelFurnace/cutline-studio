"""Candidate identity and artifact integrity checks; media is exercised by CLI CI."""
import copy
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.v3_candidate_evidence import (
    API_VERSION, EXECUTION_SCHEMA, CASES, FILES, SCHEMA, EvidenceError, TrustedScope,
    build, canonical, compile_execution, digest, file_record, fixture_manifest,
    offline_profiles, save_json, source_identity, verify_index,
)


class CandidateEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for args in (("init", "-q"), ("config", "user.email", "fixture@example.invalid"),
                     ("config", "user.name", "Offline fixture")):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        (self.repo / "source.py").write_text("VALUE = 1\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "fixture"], check=True, capture_output=True)
        self.commit = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        self.identity = source_identity(self.commit, self.repo)

    def dossier(self):
        directory = self.root / "evidence"
        directory.mkdir()
        index = {"schema": SCHEMA, "source": self.identity, "outcome": "pass", "provider_calls": 0,
                 "production_qualified": False, "creative_status": "not_reviewed",
                 "provenance": "synthetic_offline", "cases": []}
        for name, count, silent in CASES:
            folder = directory / name
            folder.mkdir()
            # Integrity-only fixture; it is deliberately not a playable video.
            (folder / "export.mp4").write_bytes(b"integrity fixture, not media proof")
            (folder / "captions.vtt").write_bytes(b"WEBVTT\n")
            manifest = fixture_manifest(count, speech_metadata=None if silent else {"sample_count": 320000, "sample_rate": 16000})
            compiled = compile_execution(canonical(manifest), capabilities=offline_profiles(), scope=TrustedScope("owner", "default"))
            self.assertTrue(compiled.valid, compiled.issues)
            revision = compiled.revision
            nodes = [{"node_id": node.node_id, "kind": node.kind, "state": "done", "asset_revision_id": f"asset_{i:032x}"}
                     for i, node in enumerate(revision.nodes)]
            source_revisions = {node.asset_id: nodes[i]["asset_revision_id"] for i, node in enumerate(revision.nodes)
                                if node.kind in ("video", "audio")}
            source_hashes = {key: digest(value.encode()) for key, value in source_revisions.items()}
            timeline = {"duration_frames": 720, "source_hashes": source_hashes, "source_revisions": source_revisions}
            save_json(folder / "timeline.json", timeline)
            save_json(folder / "manifest.json", manifest)
            common = {"api_version": API_VERSION, "revision_id": revision.revision_id, "mode": "offline",
                      "provider_dispatch_authorized": False, "production_qualified": False}
            save_json(folder / "plan.json", {**common, "digest": revision.digest,
                "nodes": [{"id": node.node_id, "kind": node.kind, "depends_on": list(node.dependencies)} for node in revision.nodes],
                "holds": ["SYNTHETIC_MEDIA_ONLY", "CREATIVE_QUALITY_UNVERIFIED"],
                "cost": {"provider_calls": 0, "provider_charge_cents": 0, "is_paid_quote": False}})
            save_json(folder / "run.json", {**common, "id": name, "state": "review", "creative_quality": "inconclusive",
                "execution_schema": EXECUTION_SCHEMA, "timeline": manifest["timeline"], "nodes": nodes})
            save_json(folder / "verification.json", {"technical_status": "pass", "creative_status": "not_reviewed",
                "artifact_sha256": file_record(folder / "export.mp4")["sha256"],
                "timeline_digest": digest(canonical(timeline).encode()), "source_hashes": source_hashes, "source_revisions": source_revisions,
                "video": {"frame_count": 720}})
            index["cases"].append({"id": name, "shots": count, "silent": silent, "duration_frames": 720,
                "run_id": name, "execution_digest": revision.digest, "files": {p: file_record(folder / p) for p in FILES}})
        save_json(directory / "index.json", index)
        return directory, index

    def replace_index(self, directory, index):
        (directory / "index.json").write_text(canonical(index))

    def test_source_identity_requires_exact_clean_commit(self):
        self.assertEqual(self.identity["commit"], self.commit)
        self.assertEqual(self.identity["components"]["source.py"], digest(b"VALUE = 1\n"))
        with self.assertRaisesRegex(EvidenceError, "CANDIDATE_CHANGED"):
            source_identity("0" * 40, self.repo)
        (self.repo / "source.py").write_text("VALUE = 2\n")
        with self.assertRaisesRegex(EvidenceError, "SOURCE_CHECKOUT_DIRTY"):
            source_identity(self.commit, self.repo)

    def test_untracked_prompt_also_invalidates_clean_identity(self):
        (self.repo / "prompt.txt").write_text("Changed prompt")
        with self.assertRaisesRegex(EvidenceError, "SOURCE_CHECKOUT_DIRTY"):
            source_identity(self.commit, self.repo)

    def test_index_flags_cannot_hide_modified_source_bytes(self):
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                path = self.repo / "source.py"
                path.write_text("VALUE = 1\n")
                subprocess.run(["git", "-C", str(self.repo), "update-index", "--" + flag, "source.py"],
                               check=True, capture_output=True)
                self.assertEqual(source_identity(self.commit, self.repo), self.identity)
                path.write_text("VALUE = 999\n")
                self.assertEqual(subprocess.check_output(["git", "-C", str(self.repo), "status", "--porcelain"]), b"")
                with self.assertRaisesRegex(EvidenceError, "SOURCE_BYTES_OR_MODE_CHANGED"):
                    source_identity(self.commit, self.repo)
                path.write_text("VALUE = 1\n")
                subprocess.run(["git", "-C", str(self.repo), "update-index", "--no-" + flag, "source.py"],
                               check=True, capture_output=True)

    def test_disabled_git_filemode_cannot_hide_executable_change(self):
        subprocess.run(["git", "-C", str(self.repo), "config", "core.filemode", "false"],
                       check=True, capture_output=True)
        (self.repo / "source.py").chmod(0o755)
        self.assertEqual(subprocess.check_output(["git", "-C", str(self.repo), "status", "--porcelain"]), b"")
        with self.assertRaisesRegex(EvidenceError, "SOURCE_BYTES_OR_MODE_CHANGED"):
            source_identity(self.commit, self.repo)

    def test_complete_integrity_index_and_expected_source_binding(self):
        directory, index = self.dossier()
        self.assertEqual(verify_index(directory, self.identity), index)
        changed = copy.deepcopy(self.identity)
        changed["components_sha256"] = "0" * 64
        with self.assertRaisesRegex(EvidenceError, "EVIDENCE_IDENTITY_OR_GATE"):
            verify_index(directory, changed)

    def test_changed_export_or_metadata_rejected(self):
        directory, index = self.dossier()
        (directory / CASES[0][0] / "export.mp4").write_bytes(b"replaced bytes")
        with self.assertRaisesRegex(EvidenceError, "ARTIFACT_CHANGED"):
            verify_index(directory, self.identity)
        # Updating the envelope checksum alone cannot evade internal binding.
        index["cases"][0]["files"]["export.mp4"] = file_record(directory / CASES[0][0] / "export.mp4")
        self.replace_index(directory, index)
        with self.assertRaisesRegex(EvidenceError, "ARTIFACT_PROVENANCE"):
            verify_index(directory, self.identity)

    def test_changed_manifest_revision_and_nested_gates_are_rejected(self):
        directory, index = self.dossier()
        folder = directory / CASES[0][0]
        mutations = (("run.json", "revision_id", "execution_" + "0" * 64),
                     ("run.json", "provider_dispatch_authorized", True),
                     ("run.json", "creative_quality", "pass"),
                     ("run.json", "mode", "live"),
                     ("plan.json", "revision_id", "execution_" + "0" * 64),
                     ("plan.json", "production_qualified", True),
                     ("plan.json", "mode", "live"),
                     ("plan.json", "cost", {"provider_calls": 1, "provider_charge_cents": 0, "is_paid_quote": False}))
        for filename, field, value in mutations:
            with self.subTest(filename=filename, field=field):
                path = folder / filename
                original = path.read_bytes()
                changed = json.loads(original)
                changed[field] = value
                path.write_text(canonical(changed))
                envelope = copy.deepcopy(index)
                envelope["cases"][0]["files"][filename] = file_record(path)
                self.replace_index(directory, envelope)
                with self.assertRaisesRegex(EvidenceError, "ARTIFACT_PROVENANCE"):
                    verify_index(directory, self.identity)
                path.write_bytes(original)
        path = folder / "manifest.json"
        changed = json.loads(path.read_bytes())
        changed["shots"][0]["prompt"] = "A changed creative instruction with a different execution identity."
        path.write_text(canonical(changed))
        index["cases"][0]["files"]["manifest.json"] = file_record(path)
        self.replace_index(directory, index)
        with self.assertRaisesRegex(EvidenceError, "ARTIFACT_PROVENANCE"):
            verify_index(directory, self.identity)

    def test_final_validation_failure_retains_only_held_index(self):
        directory = self.root / "failed-build"
        with patch("tools.v3_candidate_evidence.source_identity", return_value=self.identity), \
             patch("tools.v3_candidate_evidence.run_case", return_value={}), \
             patch("tools.v3_candidate_evidence._verify_report", side_effect=EvidenceError("ARTIFACT_PROVENANCE")):
            with self.assertRaisesRegex(EvidenceError, "ARTIFACT_PROVENANCE"):
                build(directory, self.commit)
        saved = json.loads((directory / "index.json").read_bytes())
        self.assertEqual(saved["outcome"], "hold")
        self.assertEqual(saved["error"], "ARTIFACT_PROVENANCE")

    def test_missing_case_or_file_never_passes(self):
        directory, index = self.dossier()
        shortened = copy.deepcopy(index)
        shortened["cases"].pop()
        self.replace_index(directory, shortened)
        with self.assertRaisesRegex(EvidenceError, "CASE_SET_INCOMPLETE"):
            verify_index(directory, self.identity)
        self.replace_index(directory, index)
        (directory / CASES[1][0] / "captions.vtt").unlink()
        with self.assertRaisesRegex(EvidenceError, "ARTIFACT_UNAVAILABLE"):
            verify_index(directory, self.identity)

    def test_symlink_artifact_and_path_traversal_rejected(self):
        directory, index = self.dossier()
        path = directory / CASES[0][0] / "captions.vtt"
        original = path.read_bytes()
        path.unlink()
        outside = self.root / "outside.vtt"
        outside.write_bytes(original)
        path.symlink_to(outside)
        with self.assertRaisesRegex(EvidenceError, "ARTIFACT_UNAVAILABLE"):
            verify_index(directory, self.identity)
        index["cases"][0]["id"] = "../outside"
        self.replace_index(directory, index)
        with self.assertRaisesRegex(EvidenceError, "CASE_IDENTITY"):
            verify_index(directory, self.identity)

    def test_held_or_paid_or_creative_claim_is_not_offline_evidence(self):
        directory, index = self.dossier()
        for key, value in (("outcome", "hold"), ("provider_calls", 1), ("provider_calls", False),
                           ("production_qualified", True), ("creative_status", "pass")):
            with self.subTest(key=key, value=value):
                changed = copy.deepcopy(index)
                changed[key] = value
                self.replace_index(directory, changed)
                with self.assertRaisesRegex(EvidenceError, "EVIDENCE_IDENTITY_OR_GATE"):
                    verify_index(directory, self.identity)

    def test_report_read_is_bounded_and_unique_key_json(self):
        directory, _ = self.dossier()
        (directory / "index.json").write_bytes(b" " * 262145)
        with self.assertRaisesRegex(EvidenceError, "EVIDENCE_REPORT_SIZE"):
            verify_index(directory, self.identity)
        (directory / "index.json").write_bytes(b'{"schema":"x","schema":"y"}')
        with self.assertRaises(Exception):
            verify_index(directory, self.identity)


if __name__ == "__main__":
    unittest.main()
