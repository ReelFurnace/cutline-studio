"""Offline QA only: compare a captured health response and fixture observations.

No socket, Docker call, endpoint, supervisor or restart. The harness must supply
the *current expected* replacement, authenticated COMMITTED and the actual
responder's identity on one ordered observation stream. This comparison neither
obtains nor authenticates those facts. A passing sample does not prove even one
worker cycle ran, a queued job progressed, or spending was preserved.
"""
from dataclasses import dataclass
import json
import re


MAX_BODY = 512


@dataclass(frozen=True)
class Lifetime:
    cid: str
    boot_id: str
    pid: int
    start_ticks: int


@dataclass(frozen=True)
class ControlEvent:
    subject: Lifetime
    ordinal: int  # fixture observation order; not elapsed time
    event: str


@dataclass(frozen=True)
class HealthSample:
    responder: Lifetime
    ordinal: int
    status_code: int
    media_type: str
    body: bytes  # collector must also bound the HTTP read; this is offline only


def _positive_integer(n):
    return type(n) is int and 0 < n <= 2**63 - 1


def _is_lifetime(subject):
    return (type(subject) is Lifetime
            and type(subject.cid) is str
            and re.fullmatch(r"[0-9a-f]{64}", subject.cid) is not None
            and type(subject.boot_id) is str
            and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", subject.boot_id) is not None
            and _positive_integer(subject.pid) and _positive_integer(subject.start_ticks))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _nonstandard_constant(_name):
    raise ValueError("nonstandard JSON value")


def assess(expected, committed, health):
    """Return an evidence label, never a launch authorization."""
    if (not _is_lifetime(expected) or type(committed) is not ControlEvent
            or type(health) is not HealthSample or not _is_lifetime(committed.subject)
            or not _is_lifetime(health.responder) or not (expected == committed.subject == health.responder)):
        return "hold-identity"
    if (committed.event != "COMMITTED" or not _positive_integer(committed.ordinal)
            or not _positive_integer(health.ordinal) or committed.ordinal >= health.ordinal):
        return "hold-commit-order"
    if (type(health.status_code) is not int or health.status_code != 200
            or health.media_type != "application/json"):
        return "hold-http"
    if type(health.body) is not bytes or not 0 < len(health.body) <= MAX_BODY:
        return "hold-health-body"
    try:
        body = json.loads(health.body.decode("utf-8"), object_pairs_hook=_unique,
                          parse_constant=_nonstandard_constant)
    except (ValueError, RecursionError):
        return "hold-health-body"
    if (type(body) is not dict or set(body) != {"status", "worker", "deferred_workspaces"}
            or body["status"] != "ok" or body["worker"] != "ready"
            or type(body["deferred_workspaces"]) is not int or body["deferred_workspaces"] != 0):
        return "hold-worker-readiness"
    return "bound-health-sample-only"
