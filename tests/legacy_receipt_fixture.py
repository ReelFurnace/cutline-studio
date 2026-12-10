"""Capture actual legacy receipt WSGI responses without a worker or network.

Reuses the existing AdmissionRoutes temporary-database/authentication fixture.
Never reads environment credentials. All fixture keys are deliberately fake.
"""
from io import BytesIO
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_admission_recovery import AdmissionRoutes


def capture(case, request_id, account=None):
    account = account or case.accounts[0]
    status, headers = [], []
    def start(value, supplied):
        status.append(int(value.split()[0]))
        headers.extend(supplied)
    body = b"".join(case.studio({
        "PATH_INFO": "/api/submissions/" + request_id, "REQUEST_METHOD": "GET",
        "HTTP_COOKIE": account, "HTTP_ORIGIN": "https://fixture.example.test",
        "HTTP_X_CUTLINE_WORKSPACE": account + "/default",
        "HTTP_X_CUTLINE_REVIEW_SCOPE": account + "/default",
        "CONTENT_LENGTH": "0", "wsgi.input": BytesIO(b""),
    }, start))
    return {
        "scope": {"account": account, "workspace": "default", "header": account + "/default", "identity": account + "/default"},
        "requestId": request_id,
        "response": {"status": status[0], "headers": dict(headers), "body": json.loads(body)},
    }


def main():
    case = AdmissionRoutes()
    # A socket connection is always an error, including accidental provider use.
    with patch("socket.socket.connect", side_effect=AssertionError("offline fixture attempted network")):
        case.setUp()
        try:
            result = {}
            pending = case.payload()
            result["unknown"] = capture(case, pending["request_id"])
            code, accepted = case.call("/api/runs", pending)
            assert code == 201
            result["admitted"] = capture(case, pending["request_id"])
            assert result["admitted"]["response"]["body"]["id"] == accepted["id"]
            result["other_account"] = capture(case, pending["request_id"], case.accounts[1])
            code, conflict = case.call("/api/runs", {**pending, "voice": "Puck"})
            assert code == 409 and conflict["admission"]["status"] == "admitted"
            result["after_conflict"] = capture(case, pending["request_id"])

            interrupted = case.payload()
            interrupted_account = case.accounts[1]
            with patch.object(case.store(interrupted_account), "create", side_effect=OSError("offline interrupted before commit")):
                assert case.call("/api/runs", interrupted, interrupted_account)[0] == 503
            result["interrupted_unknown"] = capture(case, interrupted["request_id"], interrupted_account)
            assert result["interrupted_unknown"]["response"]["body"]["admission"]["status"] == "unknown"
            # GET is not reconciliation. Only the existing exclusive POST
            # replay/fenced snapshot can publish definitive rejection.
            code, rejected = case.call("/api/runs", interrupted, interrupted_account)
            assert code == 409 and rejected["admission"]["safe_to_start_new"] is True
            result["rejected"] = capture(case, interrupted["request_id"], interrupted_account)

            after_commit = case.payload()
            committed_account = case.accounts[2]
            original = case.store(committed_account).create
            def lost_ack(*args, **kwargs):
                original(*args, **kwargs)
                raise OSError("offline lost acknowledgement after local commit")
            with patch.object(case.store(committed_account), "create", side_effect=lost_ack):
                assert case.call("/api/runs", after_commit, committed_account)[0] == 503
            result["lost_ack"] = capture(case, after_commit["request_id"], committed_account)
            assert result["lost_ack"]["response"]["body"]["admission"]["status"] == "admitted"
            assert sum(len(case.store(a).list()) for a in case.accounts) == 2

            with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE": "0"}):
                case.restart()
                result["feature_disabled"] = capture(case, pending["request_id"])
                assert result["feature_disabled"]["response"]["body"]["id"] == accepted["id"]

            with patch.object(case.studio.tenants.admission, "lookup", side_effect=OSError("offline authority unavailable")):
                result["unavailable"] = capture(case, pending["request_id"])
                assert result["unavailable"]["response"]["status"] == 503

            # Reading all observed receipts must not create new queue entries.
            assert sum(len(case.store(a).list()) for a in case.accounts) == 2
            print(json.dumps(result))
        finally:
            case.doCleanups()


if __name__ == "__main__":
    main()
