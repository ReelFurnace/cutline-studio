"""Prove a fresh offline run's origin; never retrofit lineage to an old run."""
from dataclasses import asdict, dataclass
import json
import re

from ..db import Conflict
from .api import APIError, API_VERSION
from .continuity import ContinuityService, ReviewPrincipal, _require
from .continuity_repair import ContinuityRepairService
from .execution import canonical, compile_execution, digest_json
from .manifest import parse_and_validate_manifest
from .registry import offline_profiles
from .review_service import ReviewService

_KIND = "continuity_origin_v1"
_PREPARED = "continuity_repair_prepared_v1"
_MAX_PROPOSALS = 32
_SCHEMA = "cutline.continuity-origin.v1"
_SHA = re.compile(r"[0-9a-f]{64}")
_ASSET = re.compile(r"asset_[0-9a-f]{32}")
_REQUEST = re.compile(r"[A-Za-z0-9_-]{1,128}")


@dataclass(frozen=True)
class Origin:
    run_id: str
    binding_revision: str
    binding_sha256: str
    execution_revision: str
    execution_digest: str


def _origin(cx, scope, run_id):
    # V3 historical events have immutable autoincrement-like identities with
    # update/delete guards. Only the successful bound-run admission adds one.
    rows = cx.execute("SELECT node_id,CASE WHEN typeof(detail)='text' "
        "AND length(CAST(detail AS BLOB))<=2048 THEN detail END "
        "FROM v3_events WHERE run_id=? AND kind=? LIMIT 2", (run_id, _KIND)).fetchall()
    _require(len(rows) == 1 and rows[0][0] is None and rows[0][1] is not None,
             "REPAIR_ORIGIN_UNAVAILABLE")
    try:
        encoded = rows[0][1]
        value = json.loads(encoded)
        origin = Origin(**value["origin"])
        expected = {"schema": _SCHEMA, "scope": scope.to_dict(), "origin": asdict(origin)}
        _require(encoded == canonical(expected) and origin.run_id == run_id
            and bool(_ASSET.fullmatch(origin.binding_revision)) and bool(_SHA.fullmatch(origin.binding_sha256))
            and bool(_SHA.fullmatch(origin.execution_digest))
            and origin.execution_revision == "execution_" + origin.execution_digest, "REPAIR_ORIGIN_UNAVAILABLE")
        return origin
    except (ValueError, TypeError, KeyError, RecursionError):
        _require(False, "REPAIR_ORIGIN_UNAVAILABLE")


def _review_pin(owned):
    return {"session_id": owned["session_id"], "binding_sha256": digest_json(owned["binding"]),
            "decision_sha256": digest_json(owned["review"])}


def _prepared(cx, run_id):
    rows = cx.execute("SELECT node_id,CASE WHEN typeof(detail)='text' "
        "AND length(CAST(detail AS BLOB))<=2048 THEN detail END "
        "FROM v3_events WHERE run_id=? AND kind=? ORDER BY id LIMIT ?",
        (run_id, _PREPARED, _MAX_PROPOSALS + 1)).fetchall()
    _require(len(rows) <= _MAX_PROPOSALS, "REPAIR_ORIGIN_PREPARATION_LIMIT")
    result = {}
    for node_id, encoded in rows:
        try:
            row = json.loads(encoded)
            pins = row["review_pin"]
            _require(node_id is None and encoded == canonical(row) and row.keys() == {
                "proposed_binding", "repair_revision", "review_pin"}
                and pins.keys() == {"session_id", "binding_sha256", "decision_sha256"}
                and re.fullmatch(r"review_session_[0-9a-f]{32}", pins["session_id"])
                and bool(_SHA.fullmatch(pins["binding_sha256"])) and bool(_SHA.fullmatch(pins["decision_sha256"]))
                and bool(_ASSET.fullmatch(row["proposed_binding"])) and bool(_ASSET.fullmatch(row["repair_revision"])),
                "REPAIR_ORIGIN_UNAVAILABLE")
            key = (row["proposed_binding"], canonical(pins))
            _require(key not in result, "REPAIR_ORIGIN_UNAVAILABLE")
            result[key] = row["repair_revision"]
        except (ValueError, TypeError, KeyError, RecursionError):
            _require(False, "REPAIR_ORIGIN_UNAVAILABLE")
    return result


class BoundRepairProducer:
    def __init__(self, api):
        _require(api.repair_selection_enabled and api.store.scope.account_id == "owner", "REPAIR_ORIGIN_UNAVAILABLE")
        self.api, self.store = api, api.store
        self.repair = ContinuityRepairService(ContinuityService(self.store))

    def admit(self, binding_id, *, request_id, confirmed_offline):
        if confirmed_offline is not True:
            raise APIError(409, "OFFLINE_CONSENT", "Confirm a local synthetic run. No provider purchase is available.")
        if type(request_id) is not str or not _REQUEST.fullmatch(request_id):
            raise APIError(400, "REQUEST_FIELDS", "Use a bounded submission identifier.")
        request_key = "bound-repair-origin-" + digest_json({"request_id": request_id})
        with self.repair.continuity._review_lock():
            binding = self.repair._verify_current_binding_locked(binding_id)
            payload = canonical(binding.manifest)
            compiled = compile_execution(payload, capabilities=offline_profiles(), scope=self.store.scope)
            if not compiled.valid:
                raise APIError(422, "INVALID_PLAN", "The saved binding is not executable by the offline worker.",
                               details=[issue.to_dict() for issue in compiled.issues])
            revision = compiled.revision
            validation = parse_and_validate_manifest(payload, capabilities=offline_profiles())
            sources = self.api._verify_bound_media(revision, verify_bytes=True)
            self.api._assess_offline(validation, revision, sources)

            def exact(run_id):
                return Origin(run_id, binding.asset.revision_id, binding.asset.sha256,
                              revision.revision_id, revision.digest)

            def save(cx, run_id):
                self.store._event(cx, run_id, _KIND, canonical({"schema": _SCHEMA,
                    "scope": self.store.scope.to_dict(), "origin": asdict(exact(run_id))}))
                recover(cx, run_id)

            def recover(cx, run_id):
                if _origin(cx, self.store.scope, run_id) != exact(run_id):
                    raise Conflict("This submission belongs to a different saved continuity binding.")

            previous = self.store.lookup_request(request_key)
            if previous:
                with self.store.tx(False) as cx:
                    recover(cx, previous["id"])
                return self._admitted(previous["id"], replayed=True)
            if self.api.admission is None:
                raise APIError(503, "ADMISSION_UNAVAILABLE", "The shared queue authority is unavailable; no run was queued.")
            # Do not create any origin for a refusal, legacy run, or past
            # request. The origin is written only by the successful new insert.
            with self.api.admission(request_key, revision.digest, new_run=True) as ticket:
                run = self.store.create(revision, request_id=request_key, on_new_run=save, verify_replay=recover)
                ticket.confirm(run_id=run, active=True)
            return self._admitted(run, replayed=False)

    @staticmethod
    def _admitted(run_id, *, replayed):
        return {"api_version": API_VERSION, "id": run_id, "replayed": replayed,
                "provider_dispatch_authorized": False, "production_qualified": False}

    def prepare(self, run_id, *, session_id, proposed_binding):
        # Take the same reference lock as writers. Validate the private
        # origin and prior review first. Outputs remain non-executable assets.
        with self.repair.continuity._review_lock():
            with self.store.tx(False, share_reads=True, timeout=.25) as cx:
                origin = _origin(cx, self.store.scope, run_id)
                review = ReviewService(self.store, initialize=False)
                prior = review._view(cx, review._session(cx, run_id, session_id))
                bound = prior["binding"]
                _require(prior["current_binding"] is True and prior["review"] is not None
                    and bound["execution_revision_id"] == origin.execution_revision
                    and bound["execution_digest"] == origin.execution_digest, "REPAIR_ORIGIN_REVIEW_HOLD")
                target = self.repair._verify_current_binding_locked(proposed_binding)
                predecessor = self.repair._predecessor(origin.binding_revision, run_id)
                _require(predecessor["binding"]["sha256"] == origin.binding_sha256
                    and predecessor["execution_digest"] == origin.execution_digest, "REPAIR_ORIGIN_UNAVAILABLE")
                principal = self.repair.continuity._principal(ReviewPrincipal(
                    self.store.scope, review.principal_id, "authenticated-offline-repair-v1"))
                pin = _review_pin(prior)
                prepared = _prepared(cx, run_id)
                previous = prepared.get((proposed_binding, canonical(pin)))
                if previous is not None:
                    saved = self.repair.read_impact(previous)
                    verified = self.repair._verify_impact_locked(previous, expected_digest=saved["repair_set_digest"],
                        proposed_binding=proposed_binding, proposed_lineage=saved["proposed_lineage"]["record"]["revision_id"])
                    return self._proposal(previous, verified, replayed=True)
                _require(len(prepared) < _MAX_PROPOSALS, "REPAIR_ORIGIN_PREPARATION_LIMIT")
            # Save immutable lineage first. An interruption here can leave an
            # unreferenced lineage record, not a repair selection or queued job.
            lineage = self.repair._save_record("lineage", {"predecessor": predecessor,
                "target_binding": {"revision_id": target.asset.revision_id, "sha256": target.asset.sha256},
                "principal": principal})
            with self.store.tx(False, share_reads=True, timeout=.25) as cx:
                report = self.repair._report(origin.binding_revision, proposed_binding, None, lineage.revision_id)
                # Don't return a proposal for a review changed before
                # preparation completed. The later selection rechecks again.
                review._schema(cx)
                observed = review._view(cx, review._session(cx, run_id, session_id))
                _require(observed == prior, "REPAIR_ORIGIN_REVIEW_HOLD")
            saved = self.repair._save_record("repair", report)
            with self.store.tx(share_reads=True, timeout=.25) as cx:
                review._schema(cx)
                observed = review._view(cx, review._session(cx, run_id, session_id))
                _require(observed == prior and _origin(cx, self.store.scope, run_id) == origin
                         and _prepared(cx, run_id) == prepared, "REPAIR_ORIGIN_REVIEW_HOLD")
                self.store._event(cx, run_id, _PREPARED, canonical({"proposed_binding": proposed_binding,
                    "repair_revision": saved.revision_id, "review_pin": pin}))
        return self._proposal(saved.revision_id, report, replayed=False)

    @staticmethod
    def _proposal(revision_id, report, *, replayed):
        return {"api_version": API_VERSION, "repair_revision": revision_id, "replayed": replayed,
                "repair_set_digest": report["repair_set_digest"], "affected_shots": report["affected_shots"],
                "unchanged_shots": report["unchanged_shots"],
                "export_reassessment_required": report["export_reassessment_required"],
                "quality_accepted": False, "provider_dispatch_authorized": False}
