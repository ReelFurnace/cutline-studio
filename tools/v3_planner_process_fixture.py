"""One-process supervisor for fixed, non-networking #73 simulations only.

This proves a timed-out fake child can be killed and reaped. Subprocess launch,
real DNS/TLS/HTTP, descendant cleanup and provider billing remain unqualified.
The child accepts no secret, request payload, hostname, database or client.
"""
from pathlib import Path
import subprocess
import sys
import time

CASES = ("process-accepted", "dns-stall", "read-stall", "untrusted-packet")
WORK_TIMEOUT = 0.8
REAP_TIMEOUT = 0.5
RECEIPT = b"fixture-receipt-v1\n"
STALLED = {
    "dns-stall": (b"waiting-at-fake-resolve\n", "fake_dns_wait"),
    "read-stall": (b"waiting-at-fake-read\n", "fake_read_wait"),
}
BOUNDARIES = dict(STALLED.values())


def _child(case):
    if case == "process-accepted":
        sys.stdout.buffer.write(RECEIPT)
        return
    if case == "untrusted-packet":
        # Prove that caller does not expose anything unexpected from the child.
        sys.stdout.buffer.write(b"synthetic-untrusted-packet-must-not-be-exposed\n")
        return
    sys.stdout.buffer.write(STALLED[case][0])
    sys.stdout.buffer.flush()
    time.sleep(60)


def _kill_and_reap(proc):
    if proc.poll() is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=REAP_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode is not None


def supervise_fixture(case):
    if case not in CASES:
        raise ValueError("Unknown fixed process simulation")
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), case],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={}, close_fds=True,
        )
    except OSError:
        return {"outcome": "uncertain", "boundary": "child_unavailable",
                "child_started": False, "child_reaped": None, "timed_out": False,
                "elapsed_ms": round((time.monotonic() - started) * 1000)}
    outcome, boundary, timed_out = "uncertain", "unexpected_child_result", False
    try:
        # stdout is bounded by the fixed child above, which has no input or exec
        # fallback. This is not a reader for arbitrary program/provider output.
        raw, _ = proc.communicate(timeout=WORK_TIMEOUT)
        if proc.returncode == 0 and raw == RECEIPT:
            outcome, boundary = "accepted", "fake_receipt"
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        boundary = BOUNDARIES.get(exc.output, "before_known_fake_boundary")
    except OSError:
        boundary = "child_io_error"
    finally:
        reaped = _kill_and_reap(proc)
        if proc.stdout is not None:
            proc.stdout.close()
    return {"outcome": outcome if reaped else "uncertain", "boundary": boundary,
            "child_started": True, "child_reaped": reaped, "timed_out": timed_out,
            "elapsed_ms": round((time.monotonic() - started) * 1000)}


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in CASES:
        raise SystemExit(2)
    _child(sys.argv[1])
