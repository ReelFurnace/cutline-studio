"""Additional actual WSGI story captures; does not change the original six-row fixture.

Caller-supplied structural plans only. No providers, media or browser. Reuses the
existing DirectorJournalTests fixture, which denies sockets and uses a temp DB.
"""
import copy
import json
from unittest.mock import patch

from frontend_fixture import DirectorJournalTests, canonical, corpus
from cutline.v3 import director
from cutline.v3.director_journal import OfflineImportedResponses


def responses():
    fixture = DirectorJournalTests()
    fixture.setUp()
    try:
        views = {}

        def capture(path):
            before = fixture.counts()
            status, headers, body = fixture.call(path)
            if status != 200 or fixture.counts() != before or before["v3_runs"] != 0 or before["budget_records"] != 0:
                raise AssertionError("Story capture changed work or failed the real scoped read")
            return {"status": status, "headers": headers, "body": body}

        empty = capture("/api/v3/director/jobs")
        if empty["body"]["jobs"]:
            raise AssertionError("Empty history was not actually empty")

        for name, case_id in (
            ("two", "silent_window_15"), ("four", "science_prism_30"),
            ("seven", "science_water_cycle_30"), ("transformation", "recurring_glass_30"),
            ("minimum", "science_prism_30"), ("literal_text", "science_prism_30"),
            ("return_motif", "suspense_pendulum_30"),
        ):
            case = copy.deepcopy(next(item for item in corpus.CORPUS["cases"] if item["id"] == case_id))
            manifest = case["candidate"]["manifest"]
            # Reverse both raw placement arrays before saving; the validated
            # frontend projection must retain actual timeline order, not indexes.
            manifest["timeline"]["video"].reverse()
            manifest["timeline"]["audio"].reverse()
            if name == "minimum":
                case["brief"]["duration_policy"]["minimum_frames"] = 450
                manifest["duration_policy"]["minimum_frames"] = 450
            if name == "literal_text":
                manifest["shots"][0]["purpose"] = '<img src="https://example.invalid/shot" onerror="alert(1)"> Literal <script>shot</script>'
                manifest["scenes"][0]["description"] = "<iframe>scene</iframe> as text"
                manifest["events"][0]["description"] = "<script>event</script> as text"
            fixture.brief = {key: value for key, value in case["brief"].items() if key != "sources"}
            fixture.sources = case["brief"]["sources"]
            fixture.raw = canonical(case["candidate"])
            context = fixture.context(request="story-source-" + name)
            job = fixture.job(context=context, request="story-job-" + name)
            result = fixture.service.execute(job)
            if result["state"] != "valid_draft":
                raise AssertionError(f"Actual story fixture {name} failed: {result}")
            views[name] = capture(f"/api/v3/director/jobs/{job}/review")

        queued = fixture.job(context=context, request="story-queued")
        views["queued"] = capture(f"/api/v3/director/jobs/{queued}/review")

        rejected = fixture.job(context=context, request="story-rejected", responses=["invalid imported response"])
        fixture.service.execute(rejected)
        views["rejected"] = capture(f"/api/v3/director/jobs/{rejected}/review")

        uncertain = fixture.job(context=context, request="story-uncertain")
        with patch.object(OfflineImportedResponses, "__call__", side_effect=RuntimeError("private-story-fixture-marker")):
            result = fixture.service.execute(uncertain)
        if result["state"] != "uncertain":
            raise AssertionError("Uncertain callback fixture did not retain uncertainty")
        views["uncertain"] = capture(f"/api/v3/director/jobs/{uncertain}/review")
        if "private-story-fixture-marker" in canonical(views["uncertain"]):
            raise AssertionError("Private callback detail escaped")

        held = fixture.job(context=context, request="story-policy-hold")
        fixture.service.execute(held)
        # Capture while the policy mismatch is active; don't relabel a successful
        # response after the fact or resume under an incompatible policy.
        with patch.object(director, "PROMPT_VERSION", "future-incompatible-story-policy"):
            with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("No policy callback")):
                result = fixture.service.execute(held)
                if result["state"] != "policy_hold":
                    raise AssertionError("Actual policy hold not retained")
                views["policy_hold"] = capture(f"/api/v3/director/jobs/{held}/review")

        return {"empty": empty, "views": views, "provider_requests": 0, "new_runs": 0,
                "source_reviewed": False, "browser_qualified": False}
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    print(json.dumps(responses(), ensure_ascii=False))
