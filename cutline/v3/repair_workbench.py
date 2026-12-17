"""Default-off owner authoring for text-only offline continuity evidence."""
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .api import APIError, API_VERSION
from .continuity import ReviewPrincipal, _require
from .execution import canonical, compile_execution, digest_json
from .registry import offline_profiles
from .repair_origin import BoundRepairProducer, _origin
from .review_service import ReviewService, _principal_id

_SCHEMA = "cutline.offline-repair-authoring.v1"
_PRODUCER = "continuity:workbench"
_LIMIT = 128
_SHOT = re.compile(r"[a-zA-Z0-9_-]{1,80}")


class RepairWorkbench:
    def __init__(self, api):
        self.producer = BoundRepairProducer(api)
        self.store = self.producer.store
        self.repair = self.producer.repair
        self.continuity = self.repair.continuity

    def baseline(self, manifest, entities, *, confirmed_offline):
        if confirmed_offline is not True:
            raise APIError(409, "OFFLINE_CONSENT", "Confirm that this is a private offline draft.")
        if (not isinstance(entities, list) or not entities
                or any(type(e) is not dict or e.get("reference_requirement") != "optional" for e in entities)):
            raise APIError(400, "OFFLINE_INPUT_ONLY", "Declare one or more optional-reference entities; do not upload reference or rights records.")
        if type(manifest) is not dict:
            raise APIError(400, "REQUEST_FIELDS", "Use a versioned offline draft object.")
        payload = {"draft": manifest, "entities": entities}
        with self.continuity._review_lock():
            identity = digest_json(payload)
            cached = self._existing(identity)
            if cached:
                return self._baseline(cached.revision_id, replayed=True)
            self._preview(manifest)
            self._capacity(2)
            principal = ReviewPrincipal(self.store.scope, _principal_id(self.store.scope), "authenticated-offline-draft-v1")
            bible = self.continuity.publish_bible("offline_" + identity[:20], entities, principal=principal)
            binding = self._bind(manifest, bible.revision_id)
            self._remember(identity, binding)
            return self._baseline(binding.revision_id, replayed=False)

    @staticmethod
    def _baseline(binding, *, replayed):
        return {"api_version": API_VERSION, "binding_revision": binding, "replayed": replayed,
                "provider_dispatch_authorized": False, "production_qualified": False}

    def read(self, run_id):
        with self.continuity._review_lock(), self.store.tx(False, share_reads=True, timeout=.25) as cx:
            origin = _origin(cx, self.store.scope, run_id)
            binding = self.repair._verify_current_binding_locked(origin.binding_revision)
            _require(binding.asset.sha256 == origin.binding_sha256, "REPAIR_ORIGIN_UNAVAILABLE")
            return {"api_version": API_VERSION, "run_id": run_id,
                    "shots": [{"id": shot["id"], "prompt": shot["prompt"]} for shot in binding.document["draft"]["shots"]],
                    "provider_dispatch_authorized": False}

    def edit(self, run_id, session_id, shot_id, prompt):
        if (type(shot_id) is not str or _SHOT.fullmatch(shot_id) is None or type(prompt) is not str
                or not 1 <= len(prompt.strip()) <= 1500):
            raise APIError(400, "REQUEST_FIELDS", "Choose a saved shot and provide a bounded shot prompt.")
        prompt = prompt.strip()
        with self.continuity._review_lock():
            with self.store.tx(False, share_reads=True, timeout=.25) as cx:
                origin = _origin(cx, self.store.scope, run_id)
                review = ReviewService(self.store, initialize=False)
                prior = review._view(cx, review._session(cx, run_id, session_id))
                _require(prior["current_binding"] is True and prior["review"] is not None
                    and prior["binding"]["execution_revision_id"] == origin.execution_revision
                    and prior["binding"]["execution_digest"] == origin.execution_digest, "REPAIR_ORIGIN_REVIEW_HOLD")
                before = self.repair._verify_current_binding_locked(origin.binding_revision)
                _require(before.asset.sha256 == origin.binding_sha256, "REPAIR_ORIGIN_UNAVAILABLE")
                document = before.document
                draft = document["draft"]
                match = next((s for s in draft["shots"] if s["id"] == shot_id), None)
                if match is None or match["prompt"] == prompt:
                    raise APIError(400, "OFFLINE_PROMPT_EDIT", "Change the prompt of one saved shot.")
                match["prompt"] = prompt
                identity = digest_json({"run_id": run_id, "origin": origin.binding_sha256, "shot": shot_id, "prompt": prompt})
                saved = self._existing(identity)
                if saved is None:
                    self._preview(draft)
                    self._capacity(1)
            if saved is None:
                saved = self._bind(draft, document["bible"]["revision_id"])
                self._remember(identity, saved)
        # Prepare reopens and revalidates the exact owned Review after the
        # draft is saved. No authoring fact confers consent or selection.
        return self.producer.prepare(run_id, session_id=session_id, proposed_binding=saved.revision_id)

    def _preview(self, draft):
        # The browser contributes creative inputs, no media, rights assertions
        # or artifact provenance. The real local compiler is authoritative.
        if (draft.get("assets") != [] or type(draft.get("shots")) is not list
                or any(type(shot) is not dict or type(shot.get("generation")) is not dict
                    or shot["generation"].get("mode") != "text_to_video"
                    or shot["generation"].get("reference_asset_ids") != [] for shot in draft["shots"])):
            raise APIError(400, "OFFLINE_INPUT_ONLY", "This workbench accepts text-only offline drafts with no reference media.")
        compiled = compile_execution(canonical(draft), capabilities=offline_profiles(), scope=self.store.scope)
        if not compiled.valid:
            raise APIError(422, "INVALID_PLAN", "The offline draft is not executable. Check shot, duration and scene fields.",
                           details=[item.to_dict() for item in compiled.issues])

    def _bind(self, draft, bible_revision):
        # Same compiler and immutable artifact shape as ContinuityService.bind;
        # the outer boundary already owns its file lock.
        content = self.continuity._compute(draft, bible_revision, ())
        binding = self.continuity._save("binding", "_continuity_binding", content)
        return self.repair._verify_current_binding_locked(binding.revision_id).asset

    @staticmethod
    def _receipt_key(identity):
        return "_repair_workbench_" + identity[:40]

    def _capacity(self, required):
        with self.store.tx(False) as cx:
            count = cx.execute("SELECT count(*) FROM v3_assets WHERE asset_id IN "
                               "('_continuity_binding','_continuity_bible')").fetchone()[0]
        _require(count + required <= _LIMIT, "REPAIR_WORKBENCH_LIMIT")

    def _existing(self, identity):
        with self.store.tx(False) as cx:
            rows = cx.execute("SELECT revision_id FROM v3_assets WHERE asset_id=? LIMIT 2",
                              (self._receipt_key(identity),)).fetchall()
        if not rows:
            return None
        _require(len(rows) == 1, "REPAIR_WORKBENCH_RECEIPT_HOLD")
        assets = self.continuity.assets
        asset = assets.get(rows[0][0])
        _require(asset.kind == "json" and asset.provenance == "derived_offline"
                 and asset.producer_node_id == _PRODUCER and asset.metadata == {"schema_version": _SCHEMA},
                 "REPAIR_WORKBENCH_RECEIPT_HOLD")
        raw = self.continuity._asset_bytes(asset, 2048)
        marker = json.loads(raw)
        binding = self.repair._verify_current_binding_locked(marker["binding_revision"]).asset
        _require(raw == self._document(identity, binding), "REPAIR_WORKBENCH_RECEIPT_HOLD")
        return binding

    def _document(self, identity, binding):
        return canonical({"schema": _SCHEMA, "scope": self.store.scope.to_dict(), "input_sha256": identity,
                          "binding_revision": binding.revision_id, "binding_sha256": binding.sha256}).encode("utf-8")

    def _remember(self, identity, binding):
        assets = self.continuity.assets
        with TemporaryDirectory(prefix="continuity-authoring-", dir=assets.private_directory("work")) as folder:
            path = Path(folder) / "receipt.json"
            path.write_bytes(self._document(identity, binding))
            assets.ingest(path, asset_id=self._receipt_key(identity), kind="json",
                          metadata={"schema_version": _SCHEMA}, provenance="derived_offline",
                          producer_node_id=_PRODUCER)
