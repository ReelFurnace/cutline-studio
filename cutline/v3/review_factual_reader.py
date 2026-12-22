"""#92 private retained-media reader. Inert unless a private caller enrolls a deck.

No startup wiring, HTTP route, schema, output mutation, decoder or provider.
Only ordinary synthetic direct Director imports may enter this pilot.
"""
from dataclasses import asdict, dataclass
from hmac import compare_digest
import re

from .director_execution import DirectorExecution
from .execution import COMPILER_VERSION, ExecutionRevision, digest_json
from .factual_diagnostics import (
    PrivateFactualDiagnostics, _OWNER, _private_flags, _review_record,
    _retained_snapshot, _verified_bytes,
)
from .review_factual_evidence import (
    CurrentCensus, CurrentRender, Locus, PinnedSource, VerifiedComparison, project,
)
from .review_service import ReviewService, _load


POLICY = "cutline.factual-fixture-authority.v1"
COMPARISON = "cutline.factual-fixture-comparison.v1"
_SHA = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Deck:
    # These are pinned from a separately reviewed exact fixture manifest, NOT
    # read from runtime HTTP, a saved Review report, or the source itself.
    retention_sha256: str
    census: CurrentCensus
    comparisons: tuple[VerifiedComparison, ...]
    sources: tuple[PinnedSource, ...]


@dataclass(frozen=True)
class Enrollment:
    # The internal server fixture registry owns this revision, the expected
    # deck digest, and the exact allowed scanner + comparator version IDs.
    # On an authorized registry refresh increment generation (no ABA).
    generation: int
    expected_deck_sha256: str
    scanner_id: str
    scanner_method: str
    comparator_id: str
    current_sources: tuple[PinnedSource, ...]
    deck: Deck


def _identity_and_current(reader, director, run_id, session_id, cx):
    session, binding = _review_record(reader, cx, run_id, session_id)
    lineage = director.lineage(run_id)
    plan, origin, admission = lineage["binding"], lineage["origin"], lineage["admission"]
    review, execution = plan["review"], plan["execution"]
    if (lineage["scope"] != binding["scope"] or lineage["run_id"] != run_id
            or lineage["current_binding"] is not True or lineage["factual_approval"] is not False
            or lineage["lineage_kind"] != "direct_director_admission" or origin["root_run_id"] != run_id
            or origin["edits"] or origin["root_plan_id"] != lineage["plan_id"]
            or origin["root_admission_sha256"] != admission["admission_sha256"] or admission["run_id"] != run_id
            or plan["factual_intent"] != "nonfiction" or plan["source_reviewed"] is not False
            or type(plan["provider_requests"]) is not int or plan["provider_requests"] != 0
            or plan["provider_dispatch_authorized"] is not False
            or review["source_support"] != "unverified" or review["response_source"] != "offline_import"
            or execution["compiler_version"] != COMPILER_VERSION
            or execution["revision_id"] != binding["execution_revision_id"]
            or execution["digest"] != binding["execution_digest"]
            or digest_json(review["manifest"]) != binding["manifest_sha256"]
            or digest_json(review["claims"]) != plan["claims_sha256"]
            or not {"SOURCE_CONTEXT_UNAVAILABLE", "SYNTHETIC_MEDIA_ONLY",
                    "PRODUCTION_PROMOTION_UNAVAILABLE"} <= set(binding["holds"])):
        raise ValueError("Not the exact retained offline fixture.")
    claims = tuple(row["id"] for row in review["claims"])
    if not 0 < len(claims) <= 12 or len(set(claims)) != len(claims):
        raise ValueError("Unsupported declared claim inventory.")
    revision = ExecutionRevision.from_dict(execution)
    timeline = _retained_snapshot(reader, cx, binding, revision)
    pins = binding["artifacts"]
    if any(pins[k]["provenance"] != "synthetic_offline"
           for k in ("_render", "_timeline", "_captions", "_verification")):
        raise ValueError("Only synthetic retained fixture outputs are enrolled.")
    tech = _load(_verified_bytes(reader, pins["_verification"], "_verification", "json"))
    audio = tech["audio"]
    frames = timeline["duration_frames"]
    # Keep any AAC-tail bytes OUT of evidence coordinates. The exact scanner
    # has to verify time-to-sample correspondence against this render profile.
    if (audio["sample_rate"] != 48000 or audio["channels"] != 2 or audio["sample_width"] != 2
            or type(audio["sample_count"]) is not int
            or not frames * 1600 <= audio["sample_count"] <= frames * 1600 + 1024
            or timeline["audio_policy"] != "external_narration"):
        raise ValueError("Unsupported qualification playback profile.")
    retention = digest_json({
        "policy": POLICY, "session_id": session["id"], "principal": reader.principal_id,
        "review_binding": digest_json(binding), "plan": lineage["plan_sha256"],
        "admission": origin["root_admission_sha256"], "journal": plan["journal_snapshot_sha256"],
        "result": plan["result_sha256"], "declared_context_revision": plan["source_context_revision_id"],
        "declared_context": plan["source_context_sha256"], "director_policy": plan["director_policy"],
        "artifact_pins": pins,
    })
    current = CurrentRender(
        scope_pin=digest_json(binding["scope"]), run_id=run_id,
        execution_revision=binding["execution_revision_id"], execution_digest=binding["execution_digest"],
        director_plan_revision=lineage["plan_id"], declared_claims_sha256=plan["claims_sha256"],
        manifest_sha256=binding["manifest_sha256"], render_revision=pins["_render"]["revision_id"],
        render_sha256=pins["_render"]["sha256"], timeline_revision=pins["_timeline"]["revision_id"],
        timeline_sha256=pins["_timeline"]["sha256"],
        source_revisions_sha256=digest_json({"revisions": timeline["source_revisions"], "hashes": timeline["source_hashes"]}),
        caption_revision=pins["_captions"]["revision_id"], caption_sha256=pins["_captions"]["sha256"],
        frames=frames, audio_samples=frames * 1600, rubric=binding["rubric"],
        appraisal_version=COMPARISON, source_policy_version=POLICY, synthetic=True,
    )
    return retention, current, tuple(sorted(claims))


def _active(cap, reader, director):
    return (type(cap) is PrivateFactualDiagnostics and _private_flags(cap._studio)
            and cap._studio.store is cap._legacy and type(reader) is ReviewService
            and type(director) is DirectorExecution and director.store is reader.store
            and reader.store.legacy is cap._legacy and reader.scope == reader.store.scope == _OWNER
            and director.scope == _OWNER.to_dict()
            and reader.store._fixture_plan_digest is None and reader.store._private_compiler is None)


@dataclass(frozen=True)
class _PinnedPolicy:
    enrollment: Enrollment

    def active_observer(self, census):
        e = self.enrollment
        return (census == e.deck.census and census.observation_authority == e.scanner_id
                and census.observation_method == e.scanner_method)

    def active_comparison(self, item):
        e = self.enrollment
        return (item in e.deck.comparisons and item.comparison_authority == e.comparator_id
                and item.comparison_version == COMPARISON)

    def source_is_current(self, current, source):
        e = self.enrollment
        # Trust includes exact document/excerpt SHA/locator/revision; stale or
        # withdrawn sources disappear from refreshed current_sources.
        return (current == e.deck.census.target and source in e.deck.sources
                and source in e.current_sources)


def _inventory_digest(target, observer_method, observer_authority, full_coverage, loci, archive, comparisons):
    # Avoid circularity: comparison rows omit only the enclosing target (bound
    # once above) and their inventory pointer (checked against this output).
    # Assertion digest and complete media locus are included, not just IDs.
    return digest_json({
        "policy": POLICY, "target": asdict(target), "observer_method": observer_method,
        "observer_authority": observer_authority, "full_coverage": full_coverage,
        "loci": [asdict(locus) for locus in loci],
        "archive": [asdict(source) for source in archive],
        "comparisons": [{"locus": asdict(row.locus), "source": asdict(row.source),
                         "authority": row.comparison_authority, "version": row.comparison_version,
                         "relation": row.relation, "reason_sha256": row.reason_sha256}
                        for row in comparisons],
    })


def _declared_obligations_ok(claims, census):
    # This deliberately narrow fixture's host-authorized obligation contract
    # is exactly one speech and one on-screen observation per declared claim.
    # Extra actually observed assertions can add holds; they cannot stand in
    # for a declared obligation or use its identity under a different basis.
    required = {(cid, medium) for cid in claims for medium in ("speech", "on_screen_text")}
    covered = [(locus.claim_id, locus.medium) for locus in census.loci
               if locus.provenance == "declared_and_observed"]
    return (set(covered) == required and len(covered) == len(required)
            and not any(locus.provenance == "observed_unplanned" and locus.claim_id in claims
                        for locus in census.loci))


def _enrolled(value):
    if (type(value) is not Enrollment or type(value.generation) is not int or value.generation < 1
            or type(value.deck) is not Deck or type(value.deck.census) is not CurrentCensus
            or type(value.deck.comparisons) is not tuple or len(value.deck.comparisons) > 24
            or any(type(row) is not VerifiedComparison for row in value.deck.comparisons)
            or type(value.deck.sources) is not tuple or len(value.deck.sources) > 24
            or any(type(source) is not PinnedSource for source in value.deck.sources)
            or type(value.current_sources) is not tuple or len(value.current_sources) > 24
            or any(type(source) is not PinnedSource for source in value.current_sources)
            or type(value.expected_deck_sha256) is not str or _SHA.fullmatch(value.expected_deck_sha256) is None
            or type(value.deck.census.loci) is not tuple or not 0 < len(value.deck.census.loci) <= 24
            or any(type(locus) is not Locus for locus in value.deck.census.loci)):
        return False
    deck = value.deck
    census = deck.census
    computed = _inventory_digest(census.target, census.observation_method, census.observation_authority,
        census.verified_full_coverage, census.loci, deck.sources, deck.comparisons)
    if (computed != census.archival_inventory_pin
            or any(row.inventory_pin != computed or row.target != census.target for row in deck.comparisons)):
        return False
    return compare_digest(digest_json(asdict(deck)), value.expected_deck_sha256)


def read_private_factual_projection(capability, reader, director, run_id, session_id, *, trusted_registry):
    """Private offline only. None means unavailable; no state or legacy response changes.

    `trusted_registry` is owned by the trusted server/fixture process and returns
    an ACTIVE immutable Enrollment by scope/epoch after checking exact archive
    authorization. This function is never called with a registry from HTTP,
    environment JSON, model text, or provided mutable eval files.
    """
    try:
        if not _active(capability, reader, director):
            return None
        start = trusted_registry()
        if not _enrolled(start):
            return None
        with reader.store.tx(False, share_reads=True) as cx:
            first = _identity_and_current(reader, director, run_id, session_id, cx)
        target = start.deck.census.target
        if (first[:2] != (start.deck.retention_sha256, target)
                or not _declared_obligations_ok(first[2], start.deck.census)):
            return None
        # Only the stock 30fps/48k deck has this exact alignment; scanner
        # must separately qualify PCM/PTS origin and canonical decoded bytes.
        for locus in start.deck.census.loci:
            if locus.medium == "speech" and locus.output_samples is not None:
                a, b = locus.output_samples
                if locus.output_frames != (a // 1600, (b + 1599) // 1600):
                    return None
        result = project(target, start.deck.census, start.deck.comparisons, policy=_PinnedPolicy(start))
        with reader.store.tx(False, share_reads=True) as cx:
            if _identity_and_current(reader, director, run_id, session_id, cx) != first:
                return None
        end = trusted_registry()
        if (not _active(capability, reader, director) or not _enrolled(end)
                or end.generation != start.generation or end != start):
            return None
        return result  # Time-of-read only; does not grant later access.
    except Exception:
        # Private optional evidence boundary. No raw exception, no traceback,
        # no fall-through success; immutable v1 route remains independent.
        return None
