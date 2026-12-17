"""Admission-only binding for one private offline narration attenuation."""
from dataclasses import replace
import json
import os
import re

from ..db import Conflict
from .execution import EXECUTION_SCHEMA, ExecutionRevision, NodeSpec, TrustedScope, canonical, digest_json


GAIN_COMPILER = "offline-native-narration-gain-admission-1"
GAIN_MANIFEST = "cutline.private-gain-admission.v1"
_GAIN_NODE = "cutline.private-gain-node.v1"
_LIMITS = "offline-native-narration-gain-limits-1"
_GAIN = 24_576
GAIN_PARK_REASON = "PRIVATE_GAIN_ADMISSION_ONLY: This private gain has no Render or Verify worker."
GAIN_PARK_EVENT = "Private gain source binding saved; no media or capacity ticket is authorized."
_SCOPE = TrustedScope("owner", "default")
_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
_ASSET = re.compile(r"asset_[a-f0-9]{32}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_PLACEMENT = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_OUTPUTS = {"_timeline": ("timeline", "json", ".json"), "_captions": ("captions", "captions", ".vtt"),
            "_parent_render": ("video", "video", ".mp4"), "_parent_verification": ("timeline", "json", ".json"),
            "_original_voice": ("audio", "audio", ".wav")}
_BYTE_LIMITS = {"json": 262_144, "captions": 1_048_576, "audio": 24 * 1024 * 1024, "video": 134_217_728}
_HOLD = "The private gain proposal lacks the exact completed narrated parent or retained source."


def _is(value, pattern):
    return type(value) is str and bool(pattern.fullmatch(value))


def _check(ok):
    if not ok:
        raise Conflict(_HOLD)


def _pin(asset):
    return {"revision_id": asset.revision_id, "sha256": asset.sha256, "size_bytes": asset.size_bytes}


def _valid_pin(value, kind):
    return (type(value) is dict and set(value) == {"revision_id", "sha256", "size_bytes"}
            and _is(value["revision_id"], _ASSET) and _is(value["sha256"], _SHA)
            and type(value["size_bytes"]) is int and 0 < value["size_bytes"] <= _BYTE_LIMITS[kind])


def _graph(doc):
    request = {"schema_version": _GAIN_NODE, "basis_sha256": digest_json(doc), "gain_q15": _GAIN}
    sources = []
    for ordinal, (logical, data) in enumerate(_OUTPUTS.items()):
        kind, artifact, suffix = data
        source = doc["inputs"][logical]["revision_id"]
        sources.append(NodeSpec(f"{kind}:gain_parent_{ordinal}", kind, (),
            canonical({**request, "source_revision_id": source}), logical, artifact, suffix))
    for n, pin in enumerate(doc["source_video"]):
        sources.append(NodeSpec(f"video:gain_source_{n}", "video", (),
            canonical({**request, "source_revision_id": pin["revision_id"]}), f"_original_video_{n}", "video", ".mp4"))
    return (*sources, NodeSpec("render:gain", "render", tuple(node.node_id for node in sources),
                    canonical(request), "_render", "video", ".mp4"),
            NodeSpec("verify:gain", "verify", ("render:gain", "captions:gain_parent_1"),
                     canonical(request), "_verification", "json", ".json"))


class PrivateGainRevision(ExecutionRevision):
    def verify(self):
        doc = self.manifest
        if (self.schema_version != EXECUTION_SCHEMA or self.compiler_version != GAIN_COMPILER
                or self.scope != _SCOPE or self.mode != "offline" or self.capability_revisions != ()
                or self.limits_version != _LIMITS or type(doc) is not dict
                or set(doc) != {"schema_version", "parent", "inputs", "source_video", "gain_q15",
                                "placement_id", "duration_frames", "source_recipe_sha256",
                                "mix_plan_sha256", "original_pcm_sha256"}
                or doc["schema_version"] != GAIN_MANIFEST or type(doc["gain_q15"]) is not int
                or doc["gain_q15"] != _GAIN or not _is(doc["placement_id"], _PLACEMENT)
                or type(doc["duration_frames"]) is not int or not 450 <= doc["duration_frames"] <= 1800
                or not all(_is(doc[key], _SHA) for key in ("source_recipe_sha256", "mix_plan_sha256", "original_pcm_sha256"))
                or type(doc["parent"]) is not dict
                or set(doc["parent"]) != {"run_id", "attempt_id", "execution_sha256", "receipt_sha256"}
                or not all(_is(doc["parent"][key], _ID) for key in ("run_id", "attempt_id"))
                or not all(_is(doc["parent"][key], _SHA) for key in ("execution_sha256", "receipt_sha256"))
                or type(doc["inputs"]) is not dict or set(doc["inputs"]) != set(_OUTPUTS)
                or not all(_valid_pin(doc["inputs"][key], kind) for key, (_, kind, _) in _OUTPUTS.items())
                or type(doc["source_video"]) is not list or not 2 <= len(doc["source_video"]) <= 5
                or not all(_valid_pin(pin, "video") for pin in doc["source_video"])
                or len({pin["revision_id"] for pin in (*doc["inputs"].values(), *doc["source_video"])})
                   != len(_OUTPUTS) + len(doc["source_video"])
                or self.draft_digest != doc["parent"]["receipt_sha256"] or self.manifest_json != canonical(doc)
                or self.nodes != _graph(doc) or self.digest != digest_json(self.content())
                or self.revision_id != "execution_" + self.digest):
            raise ValueError("The private gain admission cannot verify the exact saved request.")
        return self


def require_separate_gain_vault(cx, root):
    """Refuse a configured app vault, including an interrupted install.

    Read the reserved marker's existence, never its contents. A clean
    workspace is not permission to mount this private vault in an older
    app; old capacity readers do not understand the parked record.
    """
    if os.path.lexists(root / "admission-authority.id") or cx.execute(
            "SELECT 1 FROM main.sqlite_schema WHERE name IN "
            "('admission_authority','admission_slots','admission_requests','admission_events') LIMIT 1").fetchone():
        raise Conflict("Private gain admission requires a dedicated workspace without installed app authority.")


def _guard_gain_parent_rows(cx, revision, *, root):
    """Recheck committed identity inside the gain child admission transaction."""
    from .private_claimed_export import _load
    from .private_narrated_revision import NARRATED_EXPORT_COMPILER

    require_separate_gain_vault(cx, root)
    doc = revision.manifest
    parent, verify_pin = doc["parent"], doc["inputs"]["_parent_verification"]
    row = cx.execute("SELECT r.revision_id,r.request_digest,r.state,r.cancel_requested,t.revision_id,t.state,t.transport,"
                     "t.asset_revision_id,n.kind,n.state,n.asset_revision_id,d.document "
                     "FROM v3_runs r JOIN v3_execution_revisions d ON d.id=r.revision_id "
                     "JOIN v3_attempts t ON t.run_id=r.id "
                     "JOIN v3_nodes n ON n.run_id=r.id AND n.node_id=t.node_id WHERE r.id=? AND t.id=?",
                     (parent["run_id"], parent["attempt_id"])).fetchone()
    _check(row is not None and tuple(row)[:-1] == (
        "execution_" + parent["execution_sha256"], parent["execution_sha256"], "review", 0,
        "execution_" + parent["execution_sha256"], "completed", "local", verify_pin["revision_id"],
        "verify", "done", verify_pin["revision_id"]))
    saved_graph = json.loads(row["document"])
    _check(saved_graph["compiler_version"] == NARRATED_EXPORT_COMPILER)
    saved = _load(cx, parent["attempt_id"])
    _check(saved is not None and digest_json(saved) == parent["receipt_sha256"])
    original = {name: saved["assets"][name] for name in ("_timeline", "_captions", "_render")}
    original["voice"] = saved["narration_handoff"]["narration"]
    for pin in original.values():
        active = cx.execute(
            "SELECT t.state,t.transport,t.revision_id,t.request_digest,t.asset_revision_id,n.state,n.asset_revision_id "
            "FROM v3_attempts t JOIN v3_nodes n ON n.run_id=t.run_id AND n.node_id=t.node_id "
            "WHERE t.run_id=? AND t.id=?", (parent["run_id"], pin["producer_attempt_id"])).fetchone()
        _check(active is not None and tuple(active) == ("completed", "local",
            "execution_" + parent["execution_sha256"], pin["producer_request_sha256"],
            pin["asset_revision_id"], "done", pin["asset_revision_id"]))
    video_nodes = {node["node_id"] for node in saved_graph["nodes"] if node["kind"] == "video"}
    retained_videos = {row["asset_revision_id"] for row in cx.execute(
        "SELECT node_id,asset_revision_id FROM v3_nodes WHERE run_id=? AND kind='video' AND state='done'",
        (parent["run_id"],)) if row["node_id"] in video_nodes}
    _check(len(video_nodes) == len(retained_videos) and
           retained_videos == {pin["revision_id"] for pin in doc["source_video"]})
    for pin, kind in [(doc["inputs"][name], data[1]) for name, data in _OUTPUTS.items()] + [
            (pin, "video") for pin in doc["source_video"]]:
        row = cx.execute("SELECT kind,provenance,sha256,size_bytes FROM v3_assets WHERE revision_id=?",
                         (pin["revision_id"],)).fetchone()
        _check(row is not None and tuple(row) == (kind, "synthetic_offline", pin["sha256"], pin["size_bytes"]))


def is_parked_gain_admission(cx, run_id):
    """Recognize only an exact inactive admission record, never conceal work.

    The ordinary global capacity reconciler calls this inside its current
    read snapshot. An edited, claimed, cancelled, uncertain, unknown or
    malformed record is not recognised and is handled by ordinary policy.
    """
    row = cx.execute(
        "SELECT r.state,r.cancel_requested,r.public_error,r.revision_id,r.request_digest,e.digest,"
        "CASE WHEN length(CAST(e.document AS BLOB)) BETWEEN 1 AND 32768 THEN e.document END AS document "
        "FROM v3_runs r JOIN v3_execution_revisions e ON e.id=r.revision_id WHERE r.id=?",
        (run_id,)).fetchone()
    if row is None or tuple(row)[:3] != ("hold", 0, GAIN_PARK_REASON):
        return False
    try:
        revision = PrivateGainRevision.from_dict(json.loads(row["document"]))
        if (tuple(row)[3:6] != (revision.revision_id, revision.digest, revision.digest)
                or row["document"] != canonical(revision.to_dict())):
            return False
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return False
    nodes = cx.execute("SELECT node_id,kind,state,request_digest,dependencies,generation,claim_token,"
                       "asset_revision_id,reason FROM v3_nodes WHERE run_id=? ORDER BY ordinal LIMIT ?",
                       (run_id, len(revision.nodes) + 1)).fetchall()
    expected = [(node.node_id, node.kind, "pending", digest_json(node.to_dict()), canonical(node.dependencies),
                 0, None, None, None) for node in revision.nodes]
    if [tuple(node) for node in nodes] != expected:
        return False
    if cx.execute("SELECT 1 FROM v3_attempts WHERE run_id=? LIMIT 1", (run_id,)).fetchone():
        return False
    events = cx.execute("SELECT kind,detail,node_id FROM v3_events WHERE run_id=? ORDER BY id LIMIT 2",
                        (run_id,)).fetchall()
    return [tuple(event) for event in events] == [("admitted", GAIN_PARK_EVENT, None)]


def compile_private_gain_execution(*, parent_run_id, parent_verify_attempt_id, parent_receipt_sha256, asset_store):
    """Read exact retained parent/source proof; no claim, render or insertion."""
    from .assets import AssetStore
    from .offline_mix_plan import compile_offline_mix_plan
    from .private_claimed_export import _read_verified, reopen_completed_private_export_snapshot
    from .store import V3Store

    _check(type(asset_store) is AssetStore and type(asset_store.store) is V3Store
           and asset_store.store.scope == _SCOPE and asset_store.store._private_compiler == GAIN_COMPILER
           and _is(parent_run_id, _ID) and _is(parent_verify_attempt_id, _ID) and _is(parent_receipt_sha256, _SHA))
    # Do not loosen the child reader or make historical narrated input
    # nodes report a child/current producer. The parent gets its own exact
    # already-configured private reader on the same legacy workspace.
    parent_store = V3Store(asset_store.store.legacy, _SCOPE, initialize=False, private_narrated_worker=True)
    access = AssetStore(parent_store, require_existing=True)
    with parent_store.tx(False, share_reads=True, timeout=.25) as cx:
        require_separate_gain_vault(cx, parent_store.root)
        receipt = reopen_completed_private_export_snapshot(parent_store, cx, parent_run_id,
                                                             parent_verify_attempt_id, assets=access)
        _check(receipt is not None and receipt["technical_scope"] == "fixed_synthetic_narrated_native_profile"
               and receipt["run_id"] == parent_run_id and receipt["attempt_id"] == parent_verify_attempt_id
               and receipt["technical_verdict"] == "pass" and receipt["creative_verdict"] == "not_assessed"
               and receipt["publication_authorized"] is False and digest_json(receipt) == parent_receipt_sha256)
        voice = receipt["narration_handoff"]
        measure = receipt["measurements"]
        saved = receipt["assets"]
        parent_attempt = cx.execute("SELECT asset_revision_id FROM v3_attempts WHERE id=? AND run_id=?",
                                    (parent_verify_attempt_id, parent_run_id)).fetchone()
        _check(parent_attempt is not None)
        bound = {"_timeline": saved["_timeline"]["asset_revision_id"],
                 "_captions": saved["_captions"]["asset_revision_id"],
                 "_parent_render": saved["_render"]["asset_revision_id"],
                 "_parent_verification": parent_attempt[0],
                 "_original_voice": voice["narration"]["asset_revision_id"]}
        inputs = {}
        for name, ident in bound.items():
            artifact = access.get(ident)
            _check(artifact.kind == _OUTPUTS[name][1] and artifact.provenance == "synthetic_offline")
            access.path(artifact, verify=True)
            inputs[name] = _pin(artifact)
        timeline = json.loads(_read_verified(access, access.get(bound["_timeline"]), limit=262_144))
        plan = compile_offline_mix_plan(timeline)
        speech = [window for window in plan["windows"] if window["kind"] == "narration"]
        _check(len(speech) == 1 and plan["plan_sha256"] == measure["mix_plan_sha256"]
               and plan["audio_policy"] == "external_narration" and plan["native_audio_policy"] == "mute_all"
               and not plan["optional_tracks"] and measure["waveform"] == "pinned_waveform_verified"
               and timeline["duration_frames"] == measure["video_frames"]
               and measure["video_end_ticks"] == measure["video_frames"] * 512)
        source = speech[0]["source"]
        _check((source["revision_id"], source["sha256"], speech[0]["placement_id"]) ==
               (inputs["_original_voice"]["revision_id"], inputs["_original_voice"]["sha256"], voice["speech_placement_id"]))
        videos = []
        for placement in timeline["video"]:
            original = access.get(placement["asset_revision_id"])
            _check(original.kind == "video" and original.provenance == "synthetic_offline"
                   and timeline["source_hashes"][placement["asset_id"]] == original.sha256)
            access.path(original, verify=True)
            videos.append(_pin(original))
        doc = {"schema_version": GAIN_MANIFEST, "parent": {
                    "run_id": parent_run_id, "attempt_id": parent_verify_attempt_id,
                    "execution_sha256": receipt["execution_sha256"], "receipt_sha256": parent_receipt_sha256},
               "inputs": inputs, "source_video": videos, "gain_q15": _GAIN, "placement_id": voice["speech_placement_id"],
               "duration_frames": timeline["duration_frames"], "source_recipe_sha256": receipt["render_recipe_sha256"],
               "mix_plan_sha256": plan["plan_sha256"], "original_pcm_sha256": measure["reference_pcm_sha256"]}
        revision = PrivateGainRevision("", "", EXECUTION_SCHEMA, "offline", _SCOPE, canonical(doc),
                                       _graph(doc), (), _LIMITS, parent_receipt_sha256, GAIN_COMPILER)
        digest = digest_json(revision.content())
        try:
            revision = replace(revision, revision_id="execution_" + digest, digest=digest).verify()
        except ValueError as error:
            raise Conflict(_HOLD) from error
        _guard_gain_parent_rows(cx, revision, root=parent_store.root)
        return revision
