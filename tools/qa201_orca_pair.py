"""Scratch-only #201 A/B. Run the pinned stock gate; never relay raw child output."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time

PINS = {
    "A": ("e701f0f2fa3fbd6f466e2603478ba95e841ba786", "6d8b4520af19bc7f4519cc265aa6cf560c90898a"),
    "B": ("6ba01f8df7ccf46b7b9ce14766438f0e9b1b9320", "9dd874e9ca0e8bdd8cb19d14a5caa9e22ae1c6ab"),
}
WORKFLOW = ".github/workflows/saved-recovery-speech.yml"
STOCK_HASH = "8493f8d287777b726d3ca7342004fc08bf47b9f87badbd563aee44030937d3eb"
STEP_HASH = "a40827e1c725fe36f83e372cbbf6808fd5c2825e5326888757b41fe73b2457d8"
WINDOWS = ("renderer-control", "orca-focus-control", "orca-polite-control", "key-removal-live", "library-unavailable-reason")
BITS = set(("orca_line_seen orca_expected pulse_input_seen active_pulse_input routed_speech_stream "
            "pcm_has_speech_energy finished_quiet focus_expected dom_expected navigation_expected").split())
NUMS = set(("max_concurrent_inputs pretrigger_quiet_ms control_focus_echo_first_observed_ms "
            "control_polite_first_observed_ms settings_progress_first_observed_ms "
            "settings_field_first_observed_ms settings_terminal_first_observed_ms").split())
CI_PATHS = {".github/workflows/feature-quick.yml", ".github/workflows/verify.yml", "docs/ci-routing.md",
            "tests/test_verify_workflow_routes.py"}
DIAG_PATHS = {".github/workflows/qa201-orca-pair.yml", "tools/qa201_orca_pair.py"}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def check_inputs(repo, *, scratch=False):
    a, b = (x[0] for x in PINS.values())
    for sha, tree in PINS.values():
        if git(repo, "rev-parse", sha+"^{tree}").decode().strip() != tree:
            raise ValueError("pinned tree mismatch")
        if hashlib.sha256(git(repo, "show", sha+":"+WORKFLOW)).hexdigest() != STOCK_HASH:
            raise ValueError("stock workflow mismatch")
    if set(git(repo, "diff", "--name-only", a, b).decode().splitlines()) != CI_PATHS:
        raise ValueError("A/B application contents differ")
    if scratch:
        if git(repo, "rev-parse", "HEAD^").decode().strip() != b:
            raise ValueError("scratch must be a single commit based on B")
        if set(git(repo, "diff", "--name-only", b, "HEAD").decode().splitlines()) != DIAG_PATHS:
            raise ValueError("unexpected scratch change")


def stock_command(blob, label):
    if hashlib.sha256(blob).hexdigest() != STOCK_HASH or label not in PINS:
        raise ValueError("untrusted workflow or pair label")
    part = blob.decode().split("      - name: Capture in a private, loopback-only desktop", 1)[1]
    part = part.split("        run: |\n", 1)[1].split("      - name: Retain clips for independent listening", 1)[0]
    body = textwrap.dedent(part)
    if hashlib.sha256(body.encode()).hexdigest() != STEP_HASH or body.count("user=qa66capture\n") != 1:
        raise ValueError("unexpected capture or verification script")
    # Everything else, including PID/mount isolation, stimulus, timeouts,
    # report assertions and canonical WAV verification, is byte-identical.
    return body.replace("user=qa66capture\n", "user=qa201orca"+label.lower()+"\n")


def structural(line):
    if len(line) > 8192 or not line.startswith(b"QA66 {"):
        return None
    try:
        row = json.loads(line[5:])
    except (ValueError, UnicodeError, RecursionError):
        return None
    if type(row) is not dict or type(row.get("window")) is not str or row["window"] not in WINDOWS:
        return None
    return {"window":row["window"], **{k:row[k] for k in BITS if type(row.get(k)) is bool},
            **{k:row[k] for k in NUMS if type(row.get(k)) is int and 0 <= row[k] <= 180_000}}


def run(repo, label):
    sha, tree = PINS[label]
    check_inputs(repo, scratch=True)
    body = stock_command(git(repo, "show", sha+":"+WORKFLOW), label)
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("GITHUB_REF") != "refs/heads/qa/201-orca-pair-20261211":
        raise ValueError("hosted scratch branch only")
    with tempfile.TemporaryDirectory(prefix="pair-"+label.lower()+"-", dir=os.environ["RUNNER_TEMP"]) as folder:
        work = Path(folder)/"source"
        subprocess.run(["git", "clone", "--quiet", "--local", "--no-hardlinks", "--no-checkout", str(repo), str(work)], check=True)
        git(work, "checkout", "--quiet", "--detach", sha)
        if git(work, "rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines() != [sha, tree]:
            raise ValueError("stale source")
        dest = Path(folder)/"output"
        dest.mkdir(mode=0o700)
        home = Path(folder)/"home"
        home.mkdir(mode=0o700)
        # No token, runner commands, app settings, provider keys or secret-bearing
        # environment is passed to the stock step. Its own env -i strips again.
        env = {"PATH":"/usr/local/bin:/usr/bin:/bin", "HOME":str(home), "LANG":"C.UTF-8",
               "GITHUB_WORKSPACE":str(work), "RUNNER_TEMP":str(dest), "EXPECTED_HEAD":sha}
        started = time.monotonic()
        seen = []
        with subprocess.Popen(["/bin/bash","--noprofile","--norc","-c",body], cwd=work, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
            # Discard whole oversized lines, including continuations that happen to
            # start with our prefix. Neither raw stdout/stderr nor audio leaves the job.
            while line := child.stdout.readline(8193):
                if len(line) > 8192:
                    while not line.endswith(b"\n") and line:
                        line = child.stdout.readline(8193)
                    continue
                info = structural(line)
                if info is not None and info["window"] not in seen:
                    seen.append(info["window"])
                    print(json.dumps({"leg":label, "elapsed_ms":min(600000,round(1000*(time.monotonic()-started))),
                                      **info}, sort_keys=True), flush=True)
            rc = child.wait()
        passed = rc == 0 and tuple(seen) == WINDOWS
        print(json.dumps({"leg":label, "source":sha, "tree":tree, "stock_capture_and_pcm_validation":passed,
                          "human_listening_assessed":False, "windows_observed":len(seen)},sort_keys=True),flush=True)
        return 0 if passed else 1


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[1]
    if len(sys.argv) != 2 or sys.argv[1] not in (*PINS,"pins"):
        raise SystemExit(2)
    if sys.argv[1] == "pins":
        check_inputs(repo, scratch=True)
    else:
        raise SystemExit(run(repo, sys.argv[1]))
