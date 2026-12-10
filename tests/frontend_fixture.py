"""Return actual isolated WSGI responses for the read-only React tests.

These are caller-supplied plans. No model, provider, socket, media render or
browser is used. The component suite never substitutes a successful save.
"""
import copy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cutline.v3.execution import canonical
from test_v3_director_journal import DirectorJournalTests, corpus


def responses():
    fixture = DirectorJournalTests()
    fixture.setUp()
    try:
        views = {}
        for name, case_id in (("two", "suspense_door_30"), ("seven", "science_water_cycle_30"),
                              ("untrusted_text", "science_prism_30"), ("unicode", "suspense_door_30"),
                              ("many_findings", "science_prism_30")):
            case = copy.deepcopy(next(case for case in corpus.CORPUS["cases"] if case["id"] == case_id))
            # Persist unordered input to prove the inspector uses timeline
            # placement order rather than array order or a fixed clip count.
            case["candidate"]["manifest"]["timeline"]["video"].reverse()
            if name == "untrusted_text":
                case["brief"]["sources"][0]["text"] = '<img src="https://example.invalid/source" onerror="alert(1)"> Literal <script>source</script>'
                case["brief"]["sources"][0]["url"] = "https://example.invalid/supplied-only"
            if name == "unicode":
                case["candidate"]["manifest"]["shots"][0]["purpose"] = "🎬" * 1001
            if name == "many_findings":
                case["candidate"]["claims"] = [
                    {"id": "bad id", "statement": "", "basis": "unsupported", "source_ids": ["missing"], "event_ids": []}
                    for _ in range(64)
                ]
            fixture.brief = {key: value for key, value in case["brief"].items() if key != "sources"}
            fixture.sources = case["brief"]["sources"]
            fixture.raw = canonical(case["candidate"])
            context = fixture.context(request="frontend-source-" + name)
            job = fixture.job(context=context, request="frontend-job-" + name)
            result = fixture.service.execute(job)
            expected = "rejected" if name == "many_findings" else "valid_draft"
            if result["state"] != expected:
                raise AssertionError(f"Frontend fixture {name} did not save in state {expected}")
            status, headers, value = fixture.call(f"/api/v3/director/jobs/{job}/review")
            if status != 200:
                raise AssertionError("The actual scoped review route did not return evidence")
            views[name] = {"status": status, "headers": headers, "body": value}
        job = fixture.job(context=context, request="frontend-rejected", responses=["invalid imported response"])
        fixture.service.execute(job)
        status, headers, value = fixture.call(f"/api/v3/director/jobs/{job}/review")
        views["rejected"] = {"status": status, "headers": headers, "body": value}
        before = fixture.counts()
        status, headers, value = fixture.call("/api/v3/director/jobs")
        if status != 200 or before != fixture.counts() or before["v3_runs"] != 0 or before["budget_records"] != 0:
            raise AssertionError("Reading the frontend fixture changed work or spending")
        return {"history": {"status": status, "headers": headers, "body": value}, "views": views,
                "provider_requests": 0, "new_runs": 0, "source_reviewed": False, "browser_qualified": False}
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    print(json.dumps(responses(), ensure_ascii=False))
