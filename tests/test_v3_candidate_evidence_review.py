"""Independent regressions for exact-source offline evidence boundaries.

These are report-integrity tests. Their small dossier helper is deliberately
not a substitute for producing or decoding real media in the candidate CLI.
"""
import copy
import json
import subprocess
from unittest import TestCase
from unittest.mock import patch

import test_v3_candidate_evidence as fixture_helpers
from tools import v3_candidate_evidence as evidence


class CandidateEvidenceBoundaryReview(TestCase):
    def setUp(self):
        self.fixture = fixture_helpers.CandidateEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.fixture.repo), *args], text=True,
        ).strip()

    def dossier(self):
        directory, index = self.fixture.dossier()
        self.assertEqual(evidence.verify_index(directory, self.fixture.identity), index)
        return directory, index

    def replace_record(self, directory, index, filename, record):
        case = index["cases"][0]
        path = directory / case["id"] / filename
        path.write_text(evidence.canonical(record))
        case["files"][filename] = evidence.file_record(path)
        self.fixture.replace_index(directory, index)

    def test_assume_unchanged_cannot_hide_changed_working_source(self):
        self.git("update-index", "--assume-unchanged", "source.py")
        (self.fixture.repo / "source.py").write_text("VALUE = 999\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaises(evidence.EvidenceError):
            evidence.source_identity(self.fixture.commit, self.fixture.repo)

    def test_skip_worktree_cannot_hide_changed_working_source(self):
        self.git("update-index", "--skip-worktree", "source.py")
        (self.fixture.repo / "source.py").write_text("VALUE = 998\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaises(evidence.EvidenceError):
            evidence.source_identity(self.fixture.commit, self.fixture.repo)

    def test_git_filemode_false_cannot_hide_changed_executable_mode(self):
        self.git("config", "core.filemode", "false")
        source = self.fixture.repo / "source.py"
        source.chmod(source.stat().st_mode | 0o111)
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaises(evidence.EvidenceError):
            evidence.source_identity(self.fixture.commit, self.fixture.repo)

    def test_run_revision_must_match_the_admitted_plan(self):
        directory, index = self.dossier()
        path = directory / index["cases"][0]["id"] / "run.json"
        run = json.loads(path.read_text())
        run["revision_id"] = "execution_" + "0" * 64
        self.replace_record(directory, index, "run.json", run)
        with self.assertRaisesRegex(evidence.EvidenceError, "ARTIFACT_PROVENANCE"):
            evidence.verify_index(directory, self.fixture.identity)

    def test_nested_offline_claims_cannot_contradict_the_envelope(self):
        directory, index = self.dossier()
        folder = directory / index["cases"][0]["id"]
        originals = {name: json.loads((folder / name).read_text())
                     for name in ("run.json", "plan.json")}
        changes = (("run.json", "mode", "live"),
                   ("run.json", "provider_dispatch_authorized", True),
                   ("run.json", "creative_quality", "pass"),
                   ("plan.json", "mode", "live"),
                   ("plan.json", "production_qualified", True))
        for filename, field, value in changes:
            with self.subTest(filename=filename, field=field):
                changed = copy.deepcopy(originals[filename])
                changed[field] = value
                self.replace_record(directory, index, filename, changed)
                with self.assertRaisesRegex(evidence.EvidenceError, "ARTIFACT_PROVENANCE"):
                    evidence.verify_index(directory, self.fixture.identity)
                self.replace_record(directory, index, filename, originals[filename])

    def test_manifest_prompt_is_bound_to_the_execution_digest(self):
        directory, index = self.dossier()
        path = directory / index["cases"][0]["id"] / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["shots"][0]["prompt"] = "A different prompt that this run never admitted."
        self.replace_record(directory, index, "manifest.json", manifest)
        with self.assertRaisesRegex(evidence.EvidenceError, "ARTIFACT_PROVENANCE"):
            evidence.verify_index(directory, self.fixture.identity)

    def test_final_validation_failure_never_publishes_a_pass_index(self):
        output = self.fixture.root / "new-evidence"

        def incomplete_case(directory, name, count, silent):
            # Fault injection at the producer/verifier boundary. A producer
            # returned incomplete records; the real final validator must hold.
            return {"id": name, "files": {}}

        with patch.object(evidence, "source_identity", return_value=self.fixture.identity), \
                patch.object(evidence, "run_case", side_effect=incomplete_case):
            with self.assertRaises(evidence.EvidenceError):
                evidence.build(output, self.fixture.commit)
        retained = json.loads((output / "index.json").read_text())
        self.assertEqual(retained["outcome"], "hold")
        self.assertIs(retained["production_qualified"], False)
        self.assertEqual(retained["error"], "CASE_IDENTITY")
