"""Offline calibration accounting, not a critic, authenticator or release gate."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import re

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}")
_SHA = re.compile(r"[a-f0-9]{64}")
_STATES = ("pass", "fail", "inconclusive")
PIN_COUNT = 8  # brief, prompt, manifest, capability, validator, critic, rubric, artifact


def _id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _reason(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 600 and len(value) <= 600


@dataclass(frozen=True)
class Case:
    attempt: str
    genre: str
    defect: str
    pins: tuple[str, ...]

    def __post_init__(self):
        if not all(_id(v) for v in (self.attempt, self.genre, self.defect)):
            raise ValueError("Invalid calibration case identifier.")
        if (type(self.pins) is not tuple or len(self.pins) != PIN_COUNT
                or not all(isinstance(p, str) and _SHA.fullmatch(p) for p in self.pins)):
            raise ValueError("Calibration inputs must have exact SHA-256 pins.")


@dataclass(frozen=True)
class Vote:
    reviewer: str
    status: str
    reason: str

    def __post_init__(self):
        if not _id(self.reviewer) or self.status not in _STATES or not _reason(self.reason):
            raise ValueError("Invalid review vote.")


@dataclass(frozen=True)
class Observation:
    case: Case
    critic: str | None = None
    votes: tuple[Vote, ...] = ()
    adjudication: Vote | None = None
    exclusion_reason: str | None = None

    def __post_init__(self):
        if type(self.case) is not Case or (self.critic is not None and self.critic not in _STATES):
            raise ValueError("Invalid calibration observation.")
        if (type(self.votes) is not tuple or len(self.votes) > 2
                or any(type(v) is not Vote for v in self.votes)
                or len({v.reviewer for v in self.votes}) != len(self.votes)):
            raise ValueError("Expected at most two distinct initial reviewers.")
        if self.adjudication is not None:
            if (type(self.adjudication) is not Vote or len(self.votes) != 2
                    or self.votes[0].status == self.votes[1].status
                    or self.adjudication.reviewer in {v.reviewer for v in self.votes}):
                raise ValueError("Adjudication requires two disagreeing independent reviewers.")
        if self.exclusion_reason is not None:
            if (not _reason(self.exclusion_reason) or self.critic is not None
                    or self.votes or self.adjudication is not None):
                raise ValueError("Excluded attempt cannot contain evaluated results.")


def _human(observation):
    if observation is None or len(observation.votes) != 2:
        return "unresolved"
    a, b = observation.votes
    if a.status == b.status:
        return a.status
    if observation.adjudication is not None:
        return observation.adjudication.status
    return "unresolved"


def summarize(plan, observations):
    """Count every predeclared attempt; input identities must be resolved by caller.

    A critic pass means a proposed verdict, never human acceptance. Missing,
    excluded, and unresolved observations stay in the planned denominator.
    No verdict here authorizes dispatch, repair, or release.
    """
    plan, observations = tuple(plan), tuple(observations)
    if not plan or any(type(c) is not Case for c in plan):
        raise ValueError("Expected a nonempty frozen calibration plan.")
    expected = {c.attempt: c for c in plan}
    if len(expected) != len(plan):
        raise ValueError("Duplicate planned attempt.")
    recorded = {}
    for o in observations:
        if (type(o) is not Observation or expected.get(o.case.attempt) != o.case
                or o.case.attempt in recorded):
            raise ValueError("Unknown, duplicate or stale observation.")
        recorded[o.case.attempt] = o

    totals = Counter()
    groups = defaultdict(Counter)
    rows = []
    for case in plan:
        o = recorded.get(case.attempt)
        human = _human(o)
        critic = o.critic if o and o.critic is not None else "unavailable"
        excluded = o is not None and o.exclusion_reason is not None
        keys = ["planned", "human_" + human, "critic_" + critic]
        if o is None:
            keys.append("missing")
        if excluded:
            keys.append("excluded")
        if human in ("pass", "fail") and critic in ("pass", "fail"):
            keys.append("decisive_comparison")
            keys.append("agreement" if human == critic else
                        "false_pass" if critic == "pass" else "false_failure")
        if human in ("pass", "fail"):
            keys.append("human_decisive")
        if o and len(o.votes) == 2 and o.votes[0].status != o.votes[1].status:
            keys.append("disagreement")
        totals.update(keys)
        groups[("genre", case.genre)].update(keys)
        groups[("defect", case.defect)].update(keys)
        rows.append({"attempt": case.attempt, "pins": case.pins,
                     "human": human, "critic": critic,
                     "missing": o is None,
                     "exclusion_reason": o.exclusion_reason if o else None,
                     "votes": o.votes if o else (),
                     "adjudication": o.adjudication if o else None})
    return {"totals": dict(totals), "groups": {
        kind: {name: dict(counts) for (k, name), counts in groups.items() if k == kind}
        for kind in ("genre", "defect")}, "attempts": tuple(rows)}


def temporal_coverage(frame_count, observed_frames, defect_start, defect_end):
    """Measure an injected half-open frame interval against actual observed indices.

    This is a synthetic coverage diagnostic, not evidence of detection or quality.
    """
    if (type(frame_count) is not int or frame_count < 1
            or type(defect_start) is not int or type(defect_end) is not int
            or not 0 <= defect_start < defect_end <= frame_count):
        raise ValueError("Invalid frame interval.")
    frames = tuple(observed_frames)
    if (any(type(i) is not int or not 0 <= i < frame_count for i in frames)
            or len(set(frames)) != len(frames)):
        raise ValueError("Invalid observed frame indices.")
    hits = sum(defect_start <= i < defect_end for i in frames)
    return {"observed": len(frames), "total": frame_count,
            "defect_frames": defect_end - defect_start, "defect_observed": hits}
