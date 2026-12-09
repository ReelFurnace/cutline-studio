"""Targeted trial-tool tests, additional to all unchanged canonical offline tests."""
from copy import deepcopy
import hashlib
import importlib.util
from itertools import combinations
import io
import json
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import test_v3_ci_inventory as fixtures
spec = importlib.util.spec_from_file_location("weighted_trial_test", ROOT / "tools/v3_ci_weighted_trial.py")
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)
ci = w.ci


def snapshot(root):
    raw = fixtures.subprocess.check_output(["git", "-C", str(root), "ls-tree", "-rz", "HEAD"])
    blobs = {}
    for entry in raw.split(b"\0"):
        if entry:
            header, path = entry.split(b"\t", 1)
            mode, kind, sha = header.decode().split()
            if path.decode() not in w.ALLOWED_CHANGES:
                blobs[path.decode()] = [mode, sha]
    return blobs


class WeightedTrialTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.InventoryQualificationTests(methodName="runTest")
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def profile(self, weights=None):
        plan, cases = ci.make_plan(self.f.root, self.f.sha, 1)
        modules = [type(case).__module__ for case in cases]
        blocks = w.safe_blocks(modules)
        return {"schema":"cutline.ci-weighted-profile.v1",
                "baseline":{"source":plan["source"],"inventory_digest":plan["inventory_digest"]},
                "allocation_policy":w.POLICY, "source_blobs":snapshot(self.f.root),
                "test_ids":plan["test_ids"],"defining_modules":modules,
                "blocks":[{"start":a,"end":b,"weight_ns":(weights or [10]*len(blocks))[i]}
                          for i,(a,b) in enumerate(blocks)]}

    def test_exact_hosted_profile_is_pinned_and_873_occurrences(self):
        profile=w.load_profile()
        self.assertEqual(len(profile["test_ids"]),873)
        self.assertEqual(profile["baseline"]["run_id"],"48285849243")
        self.assertEqual(profile["baseline"]["attempt"],1)
        self.assertEqual(profile["baseline"]["source"]["commit"],w.BASE_COMMIT)
        self.assertEqual(len(profile["blocks"]),79)
        self.assertEqual(profile["allocation_policy"],w.POLICY)

    def test_profile_hash_tampering_is_rejected(self):
        with patch.object(Path,"read_bytes",return_value=b"tampered"), self.assertRaises(ci.QualificationError):
            w.load_profile()

    def test_minimax_matches_exhaustive_oracle_including_zero_ties(self):
        rng=random.Random(151)
        for size in range(1,9):
            for _ in range(12):
                weights=[rng.randrange(0,20) for _ in range(size)]
                for shards in range(1,min(size,4)+1):
                    expected=[]
                    for cuts in combinations(range(1,size),shards-1):
                        endpoints=(*cuts,size);start=0;loads=[]
                        for end in endpoints:loads.append(sum(weights[start:end]));start=end
                        expected.append((max(loads),endpoints))
                    self.assertEqual(w.minimax(weights,shards),min(expected))
        self.assertEqual(w.minimax([0]*5,3),(0,(1,2,5)))

    def test_invalid_weights_and_impossible_cuts_rejected(self):
        for weights,shards in (([1],2),([1],0),([1],True),([-1],1),([True],1),([1.2],1)):
            with self.subTest(weights=weights,shards=shards),self.assertRaises(ci.QualificationError):
                w.minimax(weights,shards)

    def test_safe_blocks_keep_reentrant_and_overlapping_intervals_indivisible(self):
        self.assertEqual(w.safe_blocks(["A","B","A","C","B","D","E"]),[(0,5),(5,6),(6,7)])
        self.assertEqual(w.safe_blocks(["A","B","A"]),[(0,3)])

    def test_profile_compatibility_accepts_exact_source_and_only_fixed_trial_paths(self):
        profile=self.profile()
        w.compatible_source(self.f.root,self.f.sha,profile)
        for path in w.ALLOWED_CHANGES:
            target=self.f.root/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_text("trial")
        self.f.commit()
        w.compatible_source(self.f.root,self.f.sha,profile)
        self.assertEqual(ci.make_plan(self.f.root,self.f.sha,1)[0]["test_ids"],profile["test_ids"])

    def test_added_default_test_is_never_silently_covered_by_stale_weights(self):
        profile=self.profile()
        self.f.write_module("new","import unittest\nclass New(unittest.TestCase):\n    def test_added(self): pass\n")
        self.f.commit()
        with self.assertRaisesRegex(ci.QualificationError,"outside narrow"):
            w.compatible_source(self.f.root,self.f.sha,profile)

    def test_nonallowlisted_app_tool_or_test_source_change_is_rejected(self):
        profile=self.profile()
        for name in ("app.py","tools/other.py","tests/renamed.py"):
            with self.subTest(name=name):
                target=self.f.root/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_text("change")
                self.f.commit()
                with self.assertRaises(ci.QualificationError):
                    w.compatible_source(self.f.root,self.f.sha,profile)
                target.unlink();self.f.commit()

    def test_dirty_wrong_commit_or_python_helper_mismatch_rejected(self):
        profile=self.profile()
        with self.assertRaises(ci.QualificationError):
            w.compatible_source(self.f.root,"0"*40,profile)
        target=self.f.root/"dirty";target.write_text("dirty")
        with self.assertRaises(ci.QualificationError):w.compatible_source(self.f.root,self.f.sha,profile)
        target.unlink()
        for key in ("python","runner_sha256"):
            bad=deepcopy(profile);bad["baseline"]["source"][key]="changed"
            with self.assertRaises(ci.QualificationError):w.compatible_source(self.f.root,self.f.sha,bad)

    def test_order_module_mapping_or_safe_block_mismatch_rejected(self):
        profile=self.profile()
        _,cases=ci.make_plan(self.f.root,self.f.sha,1)
        for key in ("test_ids","defining_modules","blocks"):
            bad=deepcopy(profile)
            if key=="blocks":bad[key][0]["end"]+=1
            else:bad[key]=list(reversed(bad[key]))
            with self.subTest(key=key),self.assertRaises(ci.QualificationError):
                w.weighted_partition(cases,2,bad)

    def test_weighted_plan_preserves_complete_order_and_binds_profile(self):
        profile=self.profile([80,1,1])
        canonical,_=ci.make_plan(self.f.root,self.f.sha,2)
        with w.weighting(profile):
            plan,_=ci.make_plan(self.f.root,self.f.sha,2)
            self.assertEqual([x for s in plan["shards"] for x in s["test_ids"]],canonical["test_ids"])
            self.assertEqual(plan["experiment"]["profile_digest"],ci._digest(profile))
            self.assertNotEqual(plan["inventory_digest"],canonical["inventory_digest"])
            self.assertEqual(ci.make_plan(self.f.root,self.f.sha,2)[0],plan)
        self.assertIs(ci.make_plan,w._CANONICAL_MAKE_PLAN)

    def test_A_B_A_lifecycle_and_opaque_failure_qualification_unchanged(self):
        for failed in (False,True):
            with self.subTest(failed=failed):
                # Each variant needs fresh fixture modules and repository.
                f=fixtures.InventoryQualificationTests(methodName="runTest");f.setUp()
                previous=self.f;self.f=f
                try:
                    baseline,expected,module=f.reentrant_fixture(fail_second=failed)
                    profile=self.profile()
                    with w.weighting(profile),patch("sys.stderr",new_callable=io.StringIO):
                        plan,_=ci.make_plan(f.root,f.sha,1)
                        result=ci.run_shard(f.root,f.sha,plan,0,"weighted",1)
                        self.assertEqual(module.events,expected)
                        self.assertEqual(result["tests_run"],baseline.testsRun)
                        if failed:
                            self.assertEqual(result["status"],"failed")
                            with self.assertRaises(ci.QualificationError):ci.verify_results(f.root,f.sha,plan,[result],"weighted",1)
                        else:self.assertEqual(ci.verify_results(f.root,f.sha,plan,[result],"weighted",1)["tests"],3)
                        with self.assertRaises(ci.QualificationError):ci.make_plan(f.root,f.sha,2)
                finally:self.f=previous;f.doCleanups()

    def test_ordinary_qualifier_refuses_weighted_plan_and_changed_weights_refused(self):
        profile=self.profile()
        with w.weighting(profile):plan,_=ci.make_plan(self.f.root,self.f.sha,2)
        with self.assertRaises(ci.QualificationError):ci.validate_plan(self.f.root,self.f.sha,plan)
        changed=deepcopy(profile);changed["blocks"][0]["weight_ns"]+=1
        with w.weighting(changed),self.assertRaises(ci.QualificationError):
            ci.validate_plan(self.f.root,self.f.sha,plan)

    def test_synthetic_cli_plan_run_verify_and_prediction_are_not_hosted_speedup(self):
        f=self.f;profile=self.profile([90,2,1])
        plan=f.base/"weighted-plan.json";outputs=[]
        common=["--root",str(f.root),"--expected-commit",f.sha]
        with patch.object(w,"load_profile",return_value=profile),patch("sys.stderr",new_callable=io.StringIO):
            self.assertEqual(w.main(["plan",*common,"--shards","2","--output",str(plan)]),0)
            for shard in (0,1):
                result=f.base/f"result-{shard}.json";outputs.append(str(result))
                self.assertEqual(w.main(["run",*common,"--plan",str(plan),"--shard",str(shard),
                                         "--run-id","weighted","--attempt","1","--output",str(result)]),0)
            with patch("sys.stdout",new_callable=io.StringIO):
                self.assertEqual(w.main(["verify",*common,"--plan",str(plan),"--run-id","weighted","--attempt","1","--results",*outputs]),0)
                self.assertEqual(w.main(["verify",*common,"--plan",str(plan),"--run-id","wrong","--attempt","1","--results",*outputs]),1)
        self.assertFalse(w.prediction(profile,2)["hosted_speedup_verified"])


if __name__=="__main__":
    unittest.main()
