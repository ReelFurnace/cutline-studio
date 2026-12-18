"""Check the actual offline routing scripts; standard library only, no Actions/API calls."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from fnmatch import fnmatchcase
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
FULL = (WORKFLOWS / "verify.yml").read_text()
QUICK = (WORKFLOWS / "feature-quick.yml").read_text()
RELEASE = ["development", "staging", "main", "production", "release", "release/**", "hotfix", "hotfix/**"]
SHARDS = ("dev_inventory", "dev_shards", "dev_evidence", "dev_image", "dev_inventory_verify")
STAGING_TREE = "a" * 40
STAGING_NEEDS = ("ci_route", "frontend", "staging_image_arm64", "dev_evidence", "dev_image", "dev_inventory_verify")
STAGING_EVENTS = (("push", "refs/heads/staging", ""), ("pull_request", "refs/pull/42/merge", "staging"))


def flow_list(source, key):
    # These two headers intentionally use a single inline YAML list of plain glob strings.
    match = re.search(rf"^    {re.escape(key)}: \[([^\]]+)\]$", source.split("permissions:", 1)[0], re.M)
    if not match:
        raise AssertionError(f"missing push filter: {key}")
    return [part.strip().strip("'") for part in match[1].split(",")]


def job(source, key):
    result = re.search(rf"^  {key}:\n(.*?)(?=^  \w[\w-]*:|\Z)", source, re.S | re.M)
    if not result:
        raise AssertionError(f"missing job: {key}")
    return result[1]


def inline_python(key):
    block = re.search(r"^          python - <<'PY'\n(.*?)^          PY$", job(FULL, key), re.M | re.S)
    return compile(textwrap.dedent(block[1]), f"verify.yml:{key}", "exec")


def env_for(event, ref, base="", protected="false"):
    env = dict(GITHUB_EVENT_NAME=event, GITHUB_REF=ref, GITHUB_BASE_REF=base,
               GITHUB_SHA="1" * 40, GITHUB_RUN_ID="100", GITHUB_RUN_ATTEMPT="2")
    if protected is not None:
        env["GITHUB_REF_PROTECTED"] = protected
    return env


def run_script(key, env):
    with patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()):
        exec(inline_python(key), {})


def choose(env):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "result"
        run_script("ci_route", {**env, "GITHUB_OUTPUT": str(out)})
        return out.read_text().removeprefix("mode=").strip()


def results_for(mode, arm=False):
    receipt = {"source": "1" * 40, "run": "100", "attempt": "2"}
    staged = mode == "staging_parallel"
    applicable = {"ci_route": True, "offline_monolithic": mode == "monolithic",
                  "staging_image_arm64": arm, "staging_receipt": staged,
                  **{name: mode in ("parallel", "staging_parallel") for name in SHARDS}}
    results = {name: {"result": "success" if active else "skipped",
                      "outputs": dict(receipt) if active else {}} for name, active in applicable.items()}
    results["ci_route"]["outputs"]["mode"] = mode
    if staged:
        results["staging_receipt"]["outputs"].update(tree=STAGING_TREE, digest="b" * 64, artifact_id="33",
                                                     artifact_digest="c" * 64)
        for job_name in ("staging_image_arm64", "dev_inventory_verify"):
            results[job_name]["outputs"]["stage_tree"] = STAGING_TREE
    return results


def staging_needs():
    jobs = results_for("staging_parallel", arm=True)
    jobs["frontend"] = {"result": "success",
                        "outputs": {"stage_source": "1" * 40, "stage_run": "100", "stage_attempt": "2",
                                    "stage_tree": STAGING_TREE, "stage_inventory_digest": "d" * 64}}
    jobs["staging_image_arm64"]["outputs"].update(stage_tree=STAGING_TREE, stage_image="sha256:" + "e" * 64)
    jobs["dev_inventory_verify"]["outputs"].update(stage_tree=STAGING_TREE, stage_union_id="21",
                                                   stage_union_digest="f" * 64)
    jobs["dev_evidence"]["outputs"].update(stage_evidence_id="22", stage_evidence_digest="a" * 64)
    return {name: jobs[name] for name in STAGING_NEEDS}


def seal_staging(env, results):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "outputs"
        run_script("staging_receipt", {**env, "GITHUB_OUTPUT": str(out), "RUNNER_TEMP": tmp,
                                      "CHECKOUT_TREE": STAGING_TREE, "NEEDS_JSON": json.dumps(results)})
        report = (Path(tmp) / "staging-qualification.json").read_bytes()
        outputs = dict(line.split("=", 1) for line in out.read_text().splitlines())
        return json.loads(report), outputs, hashlib.sha256(report).hexdigest()


def certify(env, results, arm=False):
    run_script("offline", {**env, "NEEDS_JSON": json.dumps(results), "ARM_APPLICABLE": str(arm).lower()})


class WorkflowRoutingTests(unittest.TestCase):
    def test_push_filters_are_complementary_and_do_not_filter_pull_requests(self):
        full, quick = flow_list(FULL, "branches"), flow_list(QUICK, "branches-ignore")
        self.assertEqual(full, RELEASE)
        self.assertEqual(quick, full)
        self.assertEqual(flow_list(FULL, "tags"), ["**"])
        quick_events = QUICK.split("permissions:", 1)[0]
        self.assertNotRegex(quick_events, r"(?m)^  (pull_request|workflow_dispatch):|^    tags")
        self.assertRegex(FULL, r"(?m)^  pull_request:\n  workflow_dispatch:\npermissions:")
        for name, full_expected in (
            ("feature", False), ("feature/deep/topic", False), ("Development", False),
            ("development-backup", False), ("fix/production-create", False),
            ("development", True), ("staging", True), ("main", True), ("production", True),
            ("release", True), ("release/v1/rc", True), ("hotfix", True), ("hotfix/v1/urgent", True),
        ):
            with self.subTest(name=name):
                matches = lambda patterns: any(fnmatchcase(name, pattern) for pattern in patterns)
                self.assertEqual((matches(full), not matches(quick)), (full_expected, not full_expected))

    def test_quick_cannot_report_a_full_check_or_start_expensive_jobs(self):
        self.assertEqual(re.findall(r"^  ([\w-]+):$", QUICK.split("jobs:", 1)[1], re.M), ["feature-push-syntax"])
        self.assertIn("name: Feature push quick checks\n", QUICK)
        self.assertIn("node --check", QUICK)
        self.assertIn("compileall", QUICK)
        self.assertIn("python3 -m unittest -v tests.test_verify_workflow_routes.WorkflowRoutingTests", QUICK)
        self.assertNotRegex(QUICK, r"v3_ci_inventory|docker build|npm ci|pip install|tools/v3_candidate_evidence")
        self.assertNotRegex(QUICK, r"(?m)^\s+name: (?:offline|frontend)$")
        self.assertIn("name: Verify ReelFurnace Studio\n", FULL)
        self.assertIn("matrix:\n        shard: [0, 1, 2, 3]", job(FULL, "dev_shards"))
        self.assertIn("if: ${{ always() }}", job(FULL, "offline"))
        deploy = (WORKFLOWS / "deploy.yml").read_text()
        for constraint in ("workflows: [Verify ReelFurnace Studio]", "branches: [main]",
                           "github.event.workflow_run.event == 'push'", "actions/workflows/verify.yml"):
            self.assertIn(constraint, deploy)

    def test_full_ref_and_event_matrix(self):
        for event, ref, base, mode, arm in (
            ("push", "refs/heads/development", "", "parallel", False),
            ("push", "refs/heads/staging", "", "staging_parallel", True),
            ("push", "refs/tags/staging", "", "monolithic", False),
            ("push", "refs/heads/Staging", "", "monolithic", True),
            ("push", "refs/heads/main", "", "monolithic", False),
            ("push", "refs/heads/production", "", "monolithic", False),
            ("push", "refs/heads/release/v1", "", "monolithic", False),
            ("push", "refs/heads/hotfix/v1", "", "monolithic", False),
            ("push", "refs/tags/development", "", "monolithic", False),
            ("pull_request", "refs/pull/42/merge", "development", "parallel", False),
            ("pull_request", "refs/pull/42/merge", "Development", "monolithic", False),
            ("pull_request", "refs/pull/42/merge", "staging", "staging_parallel", True),
            ("pull_request", "refs/pull/42/head", "staging", "monolithic", True),
            ("pull_request", "refs/pull/42/merge", "Staging", "monolithic", True),
            ("pull_request", "refs/pull/42/merge", "main", "monolithic", False),
            ("pull_request", "refs/pull/42/merge", "production", "monolithic", False),
            ("pull_request", "refs/pull/42/merge", "any/other/base", "monolithic", False),
            ("workflow_dispatch", "refs/heads/feature/a", "", "parallel", False),
        ):
            with self.subTest(event=event, ref=ref, base=base):
                env = env_for(event, ref, base)
                self.assertEqual(choose(env), mode)
                certify(env, results_for(mode, arm), arm)
                with self.assertRaises(SystemExit):
                    certify(env, results_for("parallel" if mode == "monolithic" else "monolithic", arm), arm)
        condition = "github.event_name != 'workflow_dispatch' && (github.ref == 'refs/heads/staging' || github.base_ref == 'staging')"
        self.assertIn("if: " + condition, job(FULL, "staging_image_arm64"))
        self.assertIn("ARM_APPLICABLE: ${{ " + condition + " }}", job(FULL, "offline"))

    def test_manual_dispatch_refuses_release_refs_tags_and_unverified_protection(self):
        for ref, protection in [
            *(("refs/heads/" + name, "false") for name in ("development", "staging", "main", "production", "release",
                                                           "release/v1", "hotfix", "hotfix/v1/a")),
            ("refs/tags/v1", "false"), ("refs/pull/42/merge", "false"), ("refs/heads/", "false"),
            ("refs/heads/feature/a", "true"), ("refs/heads/feature/a", None),
        ]:
            env = env_for("workflow_dispatch", ref, protected=protection)
            with self.subTest(ref=ref, protection=protection):
                with self.assertRaises(SystemExit):
                    choose(env)
                with self.assertRaises(SystemExit):
                    certify(env, results_for("parallel"))

    def test_shards_and_stable_gate_require_exact_checkout_run_and_attempt(self):
        env = env_for("pull_request", "refs/pull/42/merge", "development")
        for key in ("ci_route", *SHARDS):
            for field, wrong in (("source", "2" * 40), ("run", "99"), ("attempt", "1")):
                results = results_for("parallel")
                results[key]["outputs"][field] = wrong
                with self.subTest(job=key, field=field), self.assertRaises(SystemExit):
                    certify(env, results)
            for status in ("failure", "skipped", "cancelled"):
                results = results_for("parallel")
                results[key]["result"] = status
                with self.subTest(job=key, status=status), self.assertRaises(SystemExit):
                    certify(env, results)
        for key in SHARDS:
            body = job(FULL, key)
            self.assertIn("ref: ${{ github.sha }}", body)  # PR merge checkout; manually dispatched branch exact head.
            self.assertNotIn("github.event.pull_request.head.sha", body)

    def test_staging_receipt_requires_actual_same_run_frontend_and_native_arm_witnesses(self):
        for event, ref, base in STAGING_EVENTS:
            env = env_for(event, ref, base)
            report, receipt, digest = seal_staging(env, staging_needs())
            self.assertEqual(set(report["completed"]), set(STAGING_NEEDS))
            self.assertEqual(report["frontend_inventory_digest"], "d" * 64)
            self.assertEqual(report["arm64_image_id"], "sha256:" + "e" * 64)
            self.assertEqual(report["artifacts"], {"union": {"id": "21", "digest": "f" * 64},
                                                  "evidence": {"id": "22", "digest": "a" * 64}})
            self.assertEqual(receipt, {"source": "1" * 40, "run": "100", "attempt": "2",
                                       "tree": STAGING_TREE, "digest": digest})
            results = results_for("staging_parallel", arm=True)
            results["staging_receipt"]["outputs"].update(receipt)
            certify(env, results, True)
            for key in STAGING_NEEDS:
                prefix = "stage_" if key == "frontend" else ""
                for field, bad in ((prefix + "source", "2" * 40), (prefix + "run", "99"),
                                   (prefix + "attempt", "1")):
                    invalid = staging_needs()
                    invalid[key]["outputs"][field] = bad
                    with self.subTest(event=event, job=key, field=field), self.assertRaises(SystemExit):
                        seal_staging(env, invalid)
                for state in ("failure", "cancelled", "skipped", "missing"):
                    invalid = staging_needs()
                    if state == "missing":
                        invalid.pop(key)
                    else:
                        invalid[key]["result"] = state
                    with self.subTest(event=event, job=key, status=state), self.assertRaises(SystemExit):
                        seal_staging(env, invalid)
            for key, field in (("frontend", "stage_tree"), ("frontend", "stage_inventory_digest"),
                               ("staging_image_arm64", "stage_tree"), ("staging_image_arm64", "stage_image"),
                               ("dev_inventory_verify", "stage_tree"), ("dev_inventory_verify", "stage_union_id"),
                               ("dev_inventory_verify", "stage_union_digest"), ("dev_evidence", "stage_evidence_id"),
                               ("dev_evidence", "stage_evidence_digest"), ("ci_route", "mode")):
                invalid = staging_needs()
                invalid[key]["outputs"][field] = "0" if field.endswith("_id") else "3" * 40
                with self.subTest(event=event, job=key, field=field), self.assertRaises(SystemExit):
                    seal_staging(env, invalid)
            for key, field in (("dev_inventory_verify", "stage_union_id"), ("dev_evidence", "stage_evidence_id")):
                for value in ("", "not-an-artifact-id"):
                    invalid = staging_needs()
                    invalid[key]["outputs"][field] = value
                    with self.subTest(event=event, job=key, field=field, value=value), self.assertRaises(SystemExit):
                        seal_staging(env, invalid)
            invalid = staging_needs()
            invalid["dev_evidence"]["outputs"]["stage_evidence_id"] = "21"
            with self.assertRaises(SystemExit):
                seal_staging(env, invalid)

    def test_stable_staging_gate_never_uses_stale_missing_or_unexpected_reports(self):
        for event, ref, base in STAGING_EVENTS:
            env = env_for(event, ref, base)
            for job_name in ("staging_receipt", "staging_image_arm64", *SHARDS):
                for state in ("failure", "cancelled", "skipped", "missing"):
                    invalid = results_for("staging_parallel", arm=True)
                    if state == "missing":
                        invalid.pop(job_name)
                    else:
                        invalid[job_name]["result"] = state
                    with self.subTest(event=event, job=job_name, state=state), self.assertRaises(SystemExit):
                        certify(env, invalid, True)
            for field, value in (("source", "2" * 40), ("run", "99"), ("attempt", "1"), ("tree", ""),
                                 ("digest", "not-a-digest"), ("artifact_id", ""), ("artifact_digest", "")):
                invalid = results_for("staging_parallel", arm=True)
                invalid["staging_receipt"]["outputs"][field] = value
                with self.subTest(event=event, field=field), self.assertRaises(SystemExit):
                    certify(env, invalid, True)
            for job_name, field in (("staging_receipt", "tree"), ("staging_image_arm64", "stage_tree"),
                                    ("dev_inventory_verify", "stage_tree")):
                invalid = results_for("staging_parallel", arm=True)
                invalid[job_name]["outputs"][field] = "c" * 40
                with self.subTest(event=event, job=job_name, field=field), self.assertRaises(SystemExit):
                    certify(env, invalid, True)
            with self.assertRaises(SystemExit):
                certify(env, results_for("staging_parallel", arm=True), False)
        for event, ref, base, mode, arm in (
            ("push", "refs/heads/development", "", "parallel", False),
            ("pull_request", "refs/pull/42/merge", "development", "parallel", False),
            ("push", "refs/heads/main", "", "monolithic", False),
            ("push", "refs/heads/production", "", "monolithic", False),
            ("pull_request", "refs/pull/42/head", "staging", "monolithic", True),
        ):
            env = env_for(event, ref, base)
            certify(env, results_for(mode, arm), arm)
            invalid = results_for(mode, arm)
            invalid["staging_receipt"] = results_for("staging_parallel", arm=True)["staging_receipt"]
            with self.subTest(event=event, ref=ref, base=base), self.assertRaises(SystemExit):
                certify(env, invalid, arm)
            with self.subTest(event=event, ref=ref, base=base), self.assertRaises(SystemExit):
                seal_staging(env, staging_needs())

    def test_stage_only_receipt_dependency_requires_successful_real_uploads(self):
        offline = job(FULL, "offline")
        stage = job(FULL, "staging_receipt")
        self.assertNotRegex(next(line for line in offline.splitlines() if "needs:" in line), r"\bfrontend\b")
        self.assertIn("staging_receipt]", next(line for line in offline.splitlines() if "needs:" in line))
        self.assertIn("needs: [" + ", ".join(STAGING_NEEDS) + "]", stage)
        self.assertIn("artifact_id: ${{ steps.upload_qualification.outputs.artifact-id }}", stage)
        self.assertIn("artifact_digest: ${{ steps.upload_qualification.outputs.artifact-digest }}", stage)
        self.assertIn("if-no-files-found: error", stage)
        self.assertIn("stage_union_id: ${{ steps.upload_union.outputs.artifact-id }}", job(FULL, "dev_inventory_verify"))
        self.assertIn("stage_evidence_id: ${{ steps.evidence_upload.outputs.artifact-id }}", job(FULL, "dev_evidence"))
        self.assertIn("always()", job(FULL, "dev_evidence"))
