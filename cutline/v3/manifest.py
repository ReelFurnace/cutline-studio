"""Strict, bounded creative-draft contracts for the adaptive video director.

This module is deliberately pure: it opens no files, contacts no providers, and
does not reserve money. A valid draft is NOT an executable revision. Measured
media, credential pins, immutable receipts, storage and admission belong to the
later execution boundary; ``require_execution=True`` always fails closed.
"""

from dataclasses import asdict, dataclass
import copy
from decimal import Context, Decimal, ROUND_CEILING, localcontext
import hashlib
import json
import math
import re
from typing import Mapping
import unicodedata


SCHEMA_VERSION = "cutline.v3"
ID_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"
_MICRODOLLAR = Decimal("0.000001")


@dataclass(frozen=True)
class Limits:
    """Versioned resource bounds, never creative count targets."""

    version: str = "draft-limits-1"
    max_shots: int = 24
    max_scenes: int = 16
    max_audio_segments: int = 32
    max_events: int = 64
    max_entities: int = 64
    max_assets: int = 96
    max_bytes: int = 262144
    max_depth: int = 32
    max_issues: int = 64
    fps: int = 30
    minimum_product_frames: int = 450
    maximum_product_frames: int = 1800

    def __post_init__(self):
        for name in self.__dataclass_fields__:
            if name == "version":
                continue
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError("Resource limits must be positive integers")
        if self.fps != 30 or self.minimum_product_frames > self.maximum_product_frames:
            raise ValueError("The initial product contract requires 30fps and ordered duration bounds")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("A resource profile needs a version")


@dataclass(frozen=True)
class ModeCapability:
    mode: str
    min_frames: int
    max_frames: int
    step_frames: int = 30
    min_references: int = 0
    max_references: int = 0

    def __post_init__(self):
        if not isinstance(self.mode, str) or not self.mode.strip():
            raise ValueError("A capability mode needs a name")
        values = (self.min_frames, self.max_frames, self.step_frames,
                  self.min_references, self.max_references)
        if any(type(value) is not int for value in values):
            raise ValueError("Capability bounds must be integers")
        if (self.min_frames <= 0 or self.max_frames < self.min_frames
                or self.step_frames <= 0 or self.min_references < 0
                or self.max_references < self.min_references):
            raise ValueError("Capability bounds are inconsistent")


@dataclass(frozen=True)
class CapabilityProfile:
    """Caller-owned evidence profile, not capability claims from model output.

    Prices cover only generated video output. Input media/text, narration,
    planning, evaluation and retries are intentionally not represented as free.
    A documented profile does not prove account entitlement or live quality.
    """

    profile_id: str
    revision: str
    provider: str
    model: str
    modes: tuple[ModeCapability, ...]
    sizes: tuple[tuple[int, int], ...] = ((720, 1280),)
    output_usd_per_second: Decimal | None = None
    billing_increment_frames: int = 30
    minimum_billable_frames: int = 0

    def __post_init__(self):
        for value in (self.profile_id, self.revision, self.provider, self.model):
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise ValueError("Capability identity is required and bounded")
        if (type(self.modes) is not tuple or not self.modes
                or any(not isinstance(mode, ModeCapability) for mode in self.modes)
                or len({mode.mode for mode in self.modes}) != len(self.modes)):
            raise ValueError("Capability modes must be unique frozen records")
        if (type(self.sizes) is not tuple or not self.sizes
                or any(type(size) is not tuple or len(size) != 2
                       or any(type(x) is not int or x <= 0 for x in size)
                       for size in self.sizes)):
            raise ValueError("Capability sizes must be positive width/height tuples")
        if (type(self.billing_increment_frames) is not int or self.billing_increment_frames <= 0
                or self.billing_increment_frames > 1000000000
                or type(self.minimum_billable_frames) is not int or self.minimum_billable_frames < 0
                or self.minimum_billable_frames > 1000000000):
            raise ValueError("Billing increments must be positive and minimums nonnegative")
        rate = self.output_usd_per_second
        if rate is not None and (not isinstance(rate, Decimal) or not rate.is_finite()
                                 or rate < 0 or rate > Decimal("1000000")
                                 or rate.as_tuple().exponent < -18 or len(rate.as_tuple().digits) > 32):
            raise ValueError("Video pricing must be a finite nonnegative Decimal")


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    path: str
    message: str
    action: str
    item_id: str | None = None

    def to_dict(self):
        return {"code": self.code, "path": self.path, "message": self.message,
                "action": self.action, "item_id": self.item_id}


@dataclass(frozen=True)
class ShotCostEstimate:
    shot_id: str
    billable_frames: int
    video_usd: Decimal | None

    def to_dict(self):
        return {"shot_id": self.shot_id, "billable_frames": self.billable_frames,
                "video_usd": None if self.video_usd is None else str(self.video_usd)}


@dataclass(frozen=True)
class CostEstimate:
    video_usd: Decimal | None
    shots: tuple[ShotCostEstimate, ...]
    missing_components: tuple[str, ...]
    complete: bool = False

    def to_dict(self):
        return {"video_usd": None if self.video_usd is None else str(self.video_usd),
                "shots": [shot.to_dict() for shot in self.shots],
                "missing_components": list(self.missing_components), "complete": self.complete,
                "is_reservation": False, "authorizes_dispatch": False}


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    _manifest: dict | None
    issues: tuple[ValidationIssue, ...]
    quote: CostEstimate | None = None
    digest: str | None = None
    capability_revisions: tuple[tuple[str, str], ...] = ()
    limits_version: str | None = None

    @property
    def manifest(self):
        """Return an editable copy; callers cannot mutate the validated draft."""
        return copy.deepcopy(self._manifest)

    def to_dict(self):
        return {"valid": self.valid, "manifest": self.manifest,
                "issues": [issue.to_dict() for issue in self.issues],
                "quote": None if self.quote is None else self.quote.to_dict(),
                "digest": self.digest, "capability_revisions": dict(self.capability_revisions),
                "limits_version": self.limits_version, "executable": False}


def manifest_json_schema(limits: Limits = Limits()) -> dict:
    """Return a fresh structural JSON Schema; runtime semantics remain required."""

    def obj(properties):
        return {"type": "object", "properties": properties,
                "required": list(properties), "additionalProperties": False}

    def text(maximum=8192, nullable=False, empty=False):
        return {"type": ["string", "null"] if nullable else "string",
                "minLength": 0 if empty else 1, "maxLength": maximum}

    def ident(nullable=False):
        return {"type": ["string", "null"] if nullable else "string", "pattern": ID_PATTERN}

    def number(minimum=0, maximum=None, nullable=False):
        return {"type": ["integer", "null"] if nullable else "integer", "minimum": minimum,
                "maximum": limits.maximum_product_frames if maximum is None else maximum}

    def array(items, maximum, minimum=0):
        return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}

    repeats = {"repeat_of": ident(True), "repeat_reason": text(2000, nullable=True)}
    event = obj({"id": ident(), "description": text(), **repeats})
    entity = obj({"id": ident(), "description": text()})
    scene = obj({"id": ident(), "event_ids": array(ident(), limits.max_events, 1),
                 "description": text()})
    state = obj({"entity_id": ident(), "start_state": text(2000), "end_state": text(2000),
                 "change_reason": text(2000, nullable=True)})
    generation = obj({"capability_id": text(200), "mode": text(100),
                      "duration_frames": number(1), "width": number(1, 8192),
                      "height": number(1, 8192),
                      "reference_asset_ids": array(ident(), limits.max_assets)})
    dependencies = array(ident(), limits.max_shots + limits.max_audio_segments)
    shot = obj({"id": ident(), "scene_id": ident(),
                "event_ids": array(ident(), limits.max_events, 1), "purpose": text(2000),
                "prompt": text(), "entity_states": array(state, limits.max_entities),
                "generation": generation, "depends_on": dependencies, **repeats})
    audio = obj({"id": ident(), "kind": {"type": "string", "enum": ["narration", "silence"]},
                 "text": text(16000, empty=True), "planned_duration_frames": number(1),
                 "measured_duration_frames": number(1, nullable=True),
                 "depends_on": dependencies})
    asset = obj({"id": ident(), "kind": {"type": "string", "enum": ["image"]},
                 "revision_id": ident(),
                 "sha256": {"type": ["string", "null"], "pattern": r"^[0-9a-f]{64}$"},
                 "producer_id": ident(True), "entity_ids": array(ident(), limits.max_entities)})

    def entry(source):
        return obj({"id": ident(), source: ident(), "start_frame": number(),
                    "duration_frames": number(1), "source_in_frame": number()})

    return obj({
        "schema_version": {"type": "string", "enum": [SCHEMA_VERSION]},
        "stage": {"type": "string", "enum": ["draft"]}, "revision_id": ident(),
        "duration_policy": obj({
            "minimum_frames": number(limits.minimum_product_frames, nullable=True),
            "target_frames": number(limits.minimum_product_frames),
            "maximum_frames": number(limits.minimum_product_frames),
        }),
        "entities": array(entity, limits.max_entities),
        "events": array(event, limits.max_events, 1),
        "scenes": array(scene, limits.max_scenes, 1),
        "shots": array(shot, limits.max_shots, 1),
        "audio": array(audio, limits.max_audio_segments, 1),
        "assets": array(asset, limits.max_assets),
        "timeline": obj({"duration_frames": number(limits.minimum_product_frames),
                         "video": array(entry("shot_id"), limits.max_shots, 1),
                         "audio": array(entry("audio_id"), limits.max_audio_segments, 1)}),
    })


class _Issues:
    def __init__(self, maximum):
        self.values = []
        self.maximum = maximum

    def add(self, code, path, message, action, item_id=None):
        if len(self.values) < self.maximum:
            self.values.append(ValidationIssue(code, path, message, action, item_id))


class _ParseFailure(ValueError):
    pass


def _object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _ParseFailure("DUPLICATE_KEY")
        result[key] = value
    return result


def _constant(_value):
    raise _ParseFailure("NON_FINITE_NUMBER")


def _depth_exceeded(text, maximum):
    depth = 0
    quoted = False
    escaped = False
    for character in text:
        if quoted:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quoted = False
        elif character == '"':
            quoted = True
        elif character in "[{":
            depth += 1
            if depth > maximum:
                return True
        elif character in "]}":
            depth -= 1
    return False


def _schema_check(value, schema, path, issues):
    allowed = schema["type"]
    allowed = allowed if isinstance(allowed, list) else [allowed]
    checks = {"object": type(value) is dict, "array": type(value) is list,
              "string": type(value) is str, "integer": type(value) is int,
              "null": value is None}
    if not any(checks[kind] for kind in allowed):
        issues.add("INVALID_TYPE", path, "The field has an unexpected JSON type.",
                   "Use the exact type in the manifest schema; booleans are not integers.")
        return
    if value is None:
        return
    if "enum" in schema and value not in schema["enum"]:
        issues.add("VALUE_NOT_ALLOWED", path, "The field is outside the supported contract.",
                   "Choose a value from the schema's allowed values.")
    if type(value) is dict:
        properties = schema["properties"]
        if set(value) - set(properties):
            issues.add("UNEXPECTED_FIELD", path, "Unexpected object fields are not allowed.",
                       "Remove fields absent from the versioned schema.")
        for key in schema["required"]:
            if key not in value:
                issues.add("MISSING_FIELD", f"{path}.{key}", "A required field is missing.",
                           "Provide the field, using explicit null only where permitted.")
        for key, child in properties.items():
            if key in value:
                _schema_check(value[key], child, f"{path}.{key}", issues)
    elif type(value) is list:
        if len(value) < schema["minItems"] or len(value) > schema["maxItems"]:
            issues.add("RESOURCE_LIMIT", path, "The collection is outside the resource bounds.",
                       "Use a justified structure within the versioned resource profile.")
            return
        for index, child in enumerate(value):
            _schema_check(child, schema["items"], f"{path}[{index}]", issues)
    elif type(value) is str:
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 8192):
            issues.add("TEXT_LENGTH", path, "The text length is outside the allowed bounds.",
                       "Provide bounded text appropriate to this field.")
        elif schema.get("minLength", 0) > 0 and not value.strip():
            issues.add("EMPTY_TEXT", path, "Required text cannot contain only whitespace.",
                       "Describe the intended content or use null where permitted.")
        if "pattern" in schema and re.fullmatch(schema["pattern"], value) is None:
            issues.add("INVALID_IDENTIFIER", path, "The identifier or digest has an invalid format.",
                       "Use the schema's stable identifier or lowercase SHA-256 format.")
    elif type(value) is int:
        if value < schema["minimum"] or value > schema["maximum"]:
            issues.add("VALUE_OUT_OF_RANGE", path, "The integer is outside the allowed range.",
                       "Use bounded nonnegative frame positions and positive durations.")


def _normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _duplicates(values, path, issues, item_id=None):
    if len(values) != len(set(values)):
        issues.add("DUPLICATE_REFERENCE", path, "A reference is repeated in the same list.",
                   "Keep each reference once and declare creative repetition separately.", item_id)


def _cycle(graph):
    """Kahn traversal avoids recursive graph walking on untrusted drafts."""
    pending = {node: len(edges & graph.keys()) for node, edges in graph.items()}
    dependents = {node: set() for node in graph}
    for node, edges in graph.items():
        for dependency in edges & graph.keys():
            dependents[dependency].add(node)
    ready = sorted(node for node, count in pending.items() if count == 0)
    visited = 0
    while ready:
        node = ready.pop()
        visited += 1
        for dependent in sorted(dependents[node]):
            pending[dependent] -= 1
            if pending[dependent] == 0:
                ready.append(dependent)
    return visited != len(graph)


def _validate_repeats(records, kind, field, issues):
    by_id = {record["id"]: record for record in records}
    graph = {record["id"]: set() for record in records}
    originals_by_text = {}
    for index, record in enumerate(records):
        path = f"$.{kind}[{index}]"
        target = record["repeat_of"]
        reason = record["repeat_reason"]
        if (target is None) != (reason is None):
            issues.add("REPETITION_DECLARATION", path, "Repetition needs both a target and a reason.",
                       "Declare the repeated item and its creative purpose, or set both fields to null.", record["id"])
        if target is not None:
            if target not in by_id or target == record["id"]:
                issues.add("INVALID_REPETITION_TARGET", f"{path}.repeat_of", "The repetition target is invalid.",
                           "Reference a different existing item of the same kind.", record["id"])
            else:
                graph[record["id"]].add(target)
        if target is None:
            originals_by_text.setdefault(_normalized(record[field]), []).append((record["id"], index))
    # Collections are ID-addressed, not chronological. A declared recurrence
    # may be serialized before its original without becoming invalid. For each
    # exact-content group, only one item may omit a repetition declaration.
    for originals in originals_by_text.values():
        for item_id, index in sorted(originals)[1:]:
            issues.add("UNDECLARED_REPETITION", f"$.{kind}[{index}].{field}",
                       "Repeated content needs an explicit creative reason.",
                       "Remove accidental duplication or declare purposeful recurrence.", item_id)
    if _cycle(graph):
        issues.add("REPETITION_CYCLE", f"$.{kind}", "Repetition references contain a cycle.",
                   "Anchor recurrence to an original item without circular references.")


def _validate_timeline(manifest, issues):
    timeline = manifest["timeline"]
    duration = timeline["duration_frames"]
    policy = manifest["duration_policy"]
    minimum = policy["minimum_frames"]
    if policy["target_frames"] > policy["maximum_frames"] or (minimum is not None and
            (minimum > policy["target_frames"] or minimum > policy["maximum_frames"])):
        issues.add("DURATION_POLICY", "$.duration_policy", "Minimum, target and maximum are inconsistent.",
                   "Keep an optional floor no greater than the preferred target and hard maximum.")
    if duration > policy["maximum_frames"] or (minimum is not None and duration < minimum):
        issues.add("DURATION_POLICY", "$.timeline.duration_frames", "The planned edit violates a duration boundary.",
                   "Revise relevant story coverage within the floor and maximum; do not add filler.")
    for track, collection, key, source_duration in (
            ("video", "shots", "shot_id", lambda x: x["generation"]["duration_frames"]),
            ("audio", "audio", "audio_id", lambda x: x["measured_duration_frames"]
             if x["measured_duration_frames"] is not None else x["planned_duration_frames"])):
        sources = {source["id"]: source for source in manifest[collection]}
        uses = {key_: 0 for key_ in sources}
        entries = sorted(enumerate(timeline[track]), key=lambda item: (item[1]["start_frame"], item[0]))
        cursor = 0
        for index, entry in entries:
            path = f"$.timeline.{track}[{index}]"
            if entry["start_frame"] != cursor:
                code = "TIMELINE_GAP" if entry["start_frame"] > cursor else "TIMELINE_OVERLAP"
                issues.add(code, path, "The primary track must cover the edit continuously without overlaps.",
                           "Position cuts consecutively; represent intentional audio silence as a silence segment.", entry["id"])
            cursor = max(cursor, entry["start_frame"] + entry["duration_frames"])
            source = sources.get(entry[key])
            if source is None:
                issues.add("DANGLING_REFERENCE", f"{path}.{key}", "The timeline source does not exist.",
                           "Reference an existing source of the correct kind.", entry["id"])
            else:
                uses[source["id"]] += 1
                if entry["source_in_frame"] + entry["duration_frames"] > source_duration(source):
                    issues.add("ILLEGAL_TRIM", path, "The edit extends beyond the available source duration.",
                               "Keep the trim inside measured audio or the planned generated clip.", entry["id"])
        if cursor != duration:
            issues.add("TIMELINE_COVERAGE", f"$.timeline.{track}", "The track does not end at the planned edit duration.",
                       "Cover the complete edit; explicit silence may span several visual cuts.")
        for source, count in uses.items():
            if count != 1:
                issues.add("SOURCE_PLACEMENT", f"$.timeline.{track}", "Every declared source needs exactly one placement.",
                           "Remove unused sources or declare distinct repeated items with their own IDs.", source)


def _validate_semantics(manifest, capabilities, issues):
    groups = {key: manifest[key] for key in ("entities", "events", "scenes", "shots", "audio", "assets")}
    groups["timeline.video"] = manifest["timeline"]["video"]
    groups["timeline.audio"] = manifest["timeline"]["audio"]
    ids = set()
    for group, records in groups.items():
        for index, record in enumerate(records):
            if record["id"] in ids:
                issues.add("DUPLICATE_ID", f"$.{group}[{index}].id", "IDs must be unique across the manifest.",
                           "Assign a stable unique ID and update its references.", record["id"])
            ids.add(record["id"])
    if issues.values:
        return
    entities = {x["id"]: x for x in manifest["entities"]}
    events = {x["id"]: x for x in manifest["events"]}
    scenes = {x["id"]: x for x in manifest["scenes"]}
    shots = {x["id"]: x for x in manifest["shots"]}
    audio = {x["id"]: x for x in manifest["audio"]}
    assets = {x["id"]: x for x in manifest["assets"]}
    nodes = {**shots, **audio}
    graph = {node: set(record["depends_on"]) for node, record in nodes.items()}
    covered_events = set()
    occupied_scenes = set()
    for group in ("shots", "audio"):
        for index, record in enumerate(manifest[group]):
            path = f"$.{group}[{index}].depends_on"
            _duplicates(record["depends_on"], path, issues, record["id"])
            for dependency in record["depends_on"]:
                if dependency not in nodes:
                    issues.add("DANGLING_REFERENCE", path, "A dependency node does not exist.",
                               "Depend only on an existing shot or audio node.", record["id"])
                elif dependency == record["id"]:
                    issues.add("SELF_DEPENDENCY", path, "A node cannot depend on itself.",
                               "Remove the self dependency.", record["id"])
                elif group == "audio" and dependency not in audio:
                    issues.add("DEPENDENCY_KIND", path, "Audio planning cannot depend on a generated shot.",
                               "Resolve narration before dependent visual generation.", record["id"])
    for index, scene in enumerate(manifest["scenes"]):
        path = f"$.scenes[{index}].event_ids"
        _duplicates(scene["event_ids"], path, issues, scene["id"])
        if set(scene["event_ids"]) - events.keys():
            issues.add("DANGLING_REFERENCE", path, "A scene references an unknown event.",
                       "Declare the narrative event before using it in a scene.", scene["id"])
    for index, asset in enumerate(manifest["assets"]):
        path = f"$.assets[{index}]"
        _duplicates(asset["entity_ids"], path + ".entity_ids", issues, asset["id"])
        if set(asset["entity_ids"]) - entities.keys():
            issues.add("DANGLING_REFERENCE", path + ".entity_ids", "A reference asset names an unknown entity.",
                       "Use only entities declared in this manifest.", asset["id"])
        producer = asset["producer_id"]
        if producer is not None:
            if producer not in shots:
                issues.add("REFERENCE_PRODUCER", path + ".producer_id", "A generated image reference needs a shot producer.",
                           "Reference a shot in this revision or use an external asset revision.", asset["id"])
            if asset["revision_id"] != manifest["revision_id"]:
                issues.add("REFERENCE_REVISION", path + ".revision_id", "The planned reference belongs to a different revision.",
                           "Pin the producer to this draft revision; preserve historical asset revisions separately.", asset["id"])
            if asset["sha256"] is not None:
                issues.add("FABRICATED_ASSET_DIGEST", path + ".sha256", "A future generated reference cannot claim a measured digest.",
                           "Leave future output digests null until actual media is produced and verified.", asset["id"])
    for index, shot in enumerate(manifest["shots"]):
        path = f"$.shots[{index}]"
        scene = scenes.get(shot["scene_id"])
        if scene is None:
            issues.add("DANGLING_REFERENCE", path + ".scene_id", "The shot's scene does not exist.",
                       "Assign the shot to a declared scene.", shot["id"])
        elif set(shot["event_ids"]) - set(scene["event_ids"]):
            issues.add("SCENE_MEMBERSHIP", path + ".event_ids", "The shot's events are not members of its scene.",
                       "Place the events in the intended scene or correct the shot's scene.", shot["id"])
        occupied_scenes.add(shot["scene_id"])
        covered_events.update(shot["event_ids"])
        _duplicates(shot["event_ids"], path + ".event_ids", issues, shot["id"])
        if set(shot["event_ids"]) - events.keys():
            issues.add("DANGLING_REFERENCE", path + ".event_ids", "The shot references an unknown event.",
                       "Reference a declared narrative event.", shot["id"])
        state_ids = [state["entity_id"] for state in shot["entity_states"]]
        _duplicates(state_ids, path + ".entity_states", issues, shot["id"])
        for state_index, state in enumerate(shot["entity_states"]):
            state_path = f"{path}.entity_states[{state_index}]"
            if state["entity_id"] not in entities:
                issues.add("DANGLING_REFERENCE", state_path + ".entity_id", "The shot names an unknown entity.",
                           "Declare the entity before describing its state.", shot["id"])
            if _normalized(state["start_state"]) != _normalized(state["end_state"]) and state["change_reason"] is None:
                issues.add("UNDECLARED_TRANSFORMATION", state_path, "An entity state change needs an explicit narrative reason.",
                           "Declare the intentional transformation or keep the state consistent.", shot["id"])
        request = shot["generation"]
        refs = request["reference_asset_ids"]
        _duplicates(refs, path + ".generation.reference_asset_ids", issues, shot["id"])
        for reference in refs:
            asset = assets.get(reference)
            if asset is None:
                issues.add("DANGLING_REFERENCE", path + ".generation.reference_asset_ids", "A requested reference asset does not exist.",
                           "Use an asset ID declared in this revision.", shot["id"])
                continue
            if asset["entity_ids"] and not set(asset["entity_ids"]) & set(state_ids):
                issues.add("IRRELEVANT_REFERENCE", path + ".generation.reference_asset_ids", "The reference names no entity present in this shot.",
                           "Condition only on references relevant to this shot.", shot["id"])
            producer = asset["producer_id"]
            if producer is not None:
                if producer not in shot["depends_on"]:
                    issues.add("REFERENCE_DEPENDENCY", path + ".depends_on", "The reference producer must be an explicit dependency.",
                               "Add the producer dependency so its revision is available first.", shot["id"])
                graph[shot["id"]].add(producer)
        profile = capabilities.get(request["capability_id"])
        if profile is None:
            issues.add("UNKNOWN_CAPABILITY", path + ".generation.capability_id", "No trusted capability profile supports this request.",
                       "Select a caller-provided verified or explicitly offline fixture profile.", shot["id"])
            continue
        mode = next((mode for mode in profile.modes if mode.mode == request["mode"]), None)
        if mode is None:
            issues.add("UNSUPPORTED_MODE", path + ".generation.mode", "The pinned profile does not support this mode.",
                       "Choose a documented mode from the supplied capability profile.", shot["id"])
            continue
        frames = request["duration_frames"]
        if frames < mode.min_frames or frames > mode.max_frames or frames % mode.step_frames:
            issues.add("CAPABILITY_DURATION", path + ".generation.duration_frames", "The clip duration is outside the mode's supported range or increment.",
                       "Use a supported provider duration while retaining the intended edit timing.", shot["id"])
        if (request["width"], request["height"]) not in profile.sizes or (request["width"], request["height"]) != (720, 1280):
            issues.add("CAPABILITY_SIZE", path + ".generation", "The output size is outside the initial portrait product/profile contract.",
                       "Use a profile supporting portrait 720 by 1280 output.", shot["id"])
        if not mode.min_references <= len(refs) <= mode.max_references:
            issues.add("CAPABILITY_REFERENCES", path + ".generation.reference_asset_ids", "The reference count is unsupported for this mode.",
                       "Use exactly the mode's permitted reference-input range.", shot["id"])
    for entity_id in entities:
        previous = None
        for entry in sorted(manifest["timeline"]["video"], key=lambda x: x["start_frame"]):
            shot = shots.get(entry["shot_id"])
            if shot is None:
                continue
            state = next((s for s in shot["entity_states"] if s["entity_id"] == entity_id), None)
            if state is None:
                continue
            if previous is not None and _normalized(previous) != _normalized(state["start_state"]) and state["change_reason"] is None:
                issues.add("ENTITY_DISCONTINUITY", "$.shots", "An entity's state changes between appearances without explanation.",
                           "Declare the intentional intervening change or align the states.", shot["id"])
            previous = state["end_state"]
    for index, segment in enumerate(manifest["audio"]):
        if ((segment["kind"] == "silence" and segment["text"] != "")
                or (segment["kind"] == "narration" and not segment["text"].strip())):
            issues.add("AUDIO_INTENT", f"$.audio[{index}].text", "Narration needs text; deliberate silence must have none.",
                       "Use an explicit silence segment or provide the spoken passage.", segment["id"])
    if events.keys() - covered_events:
        issues.add("UNCOVERED_EVENT", "$.events", "Some declared narrative events have no visual coverage.",
                   "Cover each relevant event or remove it from the declared story.")
    if scenes.keys() - occupied_scenes:
        issues.add("EMPTY_SCENE", "$.scenes", "Each scene needs at least one meaningful shot.",
                   "Add justified coverage or remove the unused scene.")
    if _cycle(graph):
        issues.add("DEPENDENCY_CYCLE", "$.shots", "The production dependency graph contains a cycle.",
                   "Remove circular dependencies before any execution revision is compiled.")
    _validate_repeats(manifest["events"], "events", "description", issues)
    _validate_repeats(manifest["shots"], "shots", "prompt", issues)
    _validate_timeline(manifest, issues)


def _estimate(manifest, capabilities, limits):
    costs = []
    for shot in manifest["shots"]:
        request = shot["generation"]
        profile = capabilities.get(request["capability_id"])
        if profile is None:
            return None
        frames = max(request["duration_frames"], profile.minimum_billable_frames)
        quantum = profile.billing_increment_frames
        frames = ((frames + quantum - 1) // quantum) * quantum
        cost = None
        if profile.output_usd_per_second is not None:
            with localcontext(Context(prec=50, rounding=ROUND_CEILING)):
                cost = (Decimal(frames) / Decimal(limits.fps) * profile.output_usd_per_second).quantize(
                    _MICRODOLLAR, rounding=ROUND_CEILING)
        costs.append(ShotCostEstimate(shot["id"], frames, cost))
    # Unpriced categories are not assumed free. A later complete quote may
    # establish a zero charge for a category using provider/account evidence.
    missing = ["planning", "video_inputs", "provider_text_outputs", "quality_review",
               "retry_headroom", "rendering", "storage", "export"]
    if any(segment["kind"] == "narration" for segment in manifest["audio"]):
        missing.append("narration")
    if any(shot["generation"]["reference_asset_ids"] for shot in manifest["shots"]):
        missing.append("reference_inputs")
    if any(cost.video_usd is None for cost in costs):
        missing.append("video_output_pricing")
        total = None
    else:
        # Do not inherit a caller's Decimal precision, rounding mode or traps:
        # even exact per-shot values could otherwise be rounded down by sum().
        with localcontext(Context(prec=50, rounding=ROUND_CEILING)):
            total = sum((cost.video_usd for cost in costs), Decimal(0))
    return CostEstimate(total, tuple(costs), tuple(missing))


def parse_and_validate_manifest(payload: str | bytes, *, capabilities: Mapping[str, CapabilityProfile],
                                limits: Limits = Limits(), authorized_budget_usd: Decimal | None = None,
                                require_execution: bool = False) -> ValidationResult:
    """Validate untrusted creative JSON without dispatching or authorizing work.

    ``authorized_budget_usd`` can reject a draft when its known video component
    alone exceeds the caller's ceiling. Passing this check never means the full
    plan is affordable: unpriced components and account exposure remain unknown.
    Error text never contains raw payloads, provider responses or credentials.
    """
    issues = _Issues(limits.max_issues)

    def fail(code, path, message, action):
        issues.add(code, path, message, action)
        return ValidationResult(False, None, tuple(issues.values))

    if require_execution:
        return fail("EXECUTION_NOT_SUPPORTED", "$.stage", "This boundary validates creative drafts only.",
                    "Keep live execution disabled until measured assets, credential pins, receipts and admission are integrated.")
    if not isinstance(capabilities, Mapping) or any(
            not isinstance(profile, CapabilityProfile) or key != profile.profile_id
            for key, profile in capabilities.items()):
        return fail("INVALID_CONFIGURATION", "$", "Capability configuration is invalid.",
                    "Supply caller-owned CapabilityProfile records keyed by their profile IDs.")
    if authorized_budget_usd is not None and (not isinstance(authorized_budget_usd, Decimal)
            or not authorized_budget_usd.is_finite() or authorized_budget_usd < 0):
        return fail("INVALID_CONFIGURATION", "$", "The budget ceiling must be a finite nonnegative Decimal.",
                    "Use a trusted caller budget, never a model-supplied authorization.")
    if type(payload) not in (str, bytes):
        return fail("INVALID_PAYLOAD_TYPE", "$", "The manifest must be JSON text or UTF-8 bytes.",
                    "Serialize the candidate to strict JSON before validation.")
    if len(payload) > limits.max_bytes:
        return fail("PAYLOAD_TOO_LARGE", "$", "The manifest exceeds the input byte limit.",
                    "Reduce the draft to the versioned resource limits.")
    try:
        raw = payload.encode("utf-8") if type(payload) is str else payload
        if len(raw) > limits.max_bytes:
            return fail("PAYLOAD_TOO_LARGE", "$", "The manifest exceeds the input byte limit.",
                        "Reduce the draft to the versioned resource limits.")
        text = raw.decode("utf-8")
    except UnicodeError:
        return fail("INVALID_UTF8", "$", "The manifest is not valid UTF-8.", "Provide valid Unicode JSON text.")
    if _depth_exceeded(text, limits.max_depth):
        return fail("NESTING_LIMIT", "$", "The manifest exceeds the nesting limit.",
                    "Use the documented bounded schema.")
    try:
        manifest = json.loads(text, object_pairs_hook=_object_pairs, parse_constant=_constant)
    except _ParseFailure as error:
        return fail(str(error), "$", "JSON contains duplicate fields or non-finite numbers.",
                    "Use unique field names and finite bounded values.")
    except (json.JSONDecodeError, ValueError, RecursionError):
        return fail("INVALID_JSON", "$", "The manifest is not valid strict JSON.",
                    "Return one complete JSON object without prose or code fences.")
    pending = [manifest]
    while pending:
        value = pending.pop()
        if type(value) is dict:
            pending.extend(value.values())
            pending.extend(value.keys())
        elif type(value) is list:
            pending.extend(value)
        elif type(value) is float and not math.isfinite(value):
            return fail("NON_FINITE_NUMBER", "$", "A JSON number is non-finite.", "Use bounded finite values.")
        elif type(value) is str:
            try:
                value.encode("utf-8")
            except UnicodeError:
                return fail("INVALID_UTF8", "$", "A JSON string contains an invalid Unicode surrogate.",
                            "Provide valid Unicode text without lone surrogate escapes.")
    if type(manifest) is dict:
        if manifest.get("schema_version") != SCHEMA_VERSION:
            return fail("UNSUPPORTED_VERSION", "$.schema_version", "The manifest version is unsupported.",
                        "Use the explicitly supported schema; never reinterpret legacy paid runs.")
        if manifest.get("stage") == "execution":
            return fail("EXECUTION_NOT_SUPPORTED", "$.stage", "Execution revisions are not supported at this boundary.",
                        "Submit a creative draft; do not fabricate measured timing or authorization.")
    _schema_check(manifest, manifest_json_schema(limits), "$", issues)
    if issues.values:
        return ValidationResult(False, None, tuple(issues.values))
    _validate_semantics(manifest, capabilities, issues)
    quote = _estimate(manifest, capabilities, limits)
    if (quote is not None and quote.video_usd is not None and authorized_budget_usd is not None
            and quote.video_usd > authorized_budget_usd):
        issues.add("ESTIMATE_EXCEEDS_BUDGET", "$.shots", "The known video-output estimate alone exceeds the caller's ceiling.",
                   "Revise relevant coverage or obtain a new explicit budget; an estimate is never a reservation.")
    if issues.values:
        return ValidationResult(False, None, tuple(issues.values), quote)
    selected = sorted({shot["generation"]["capability_id"] for shot in manifest["shots"]})
    # The review fingerprint covers the trusted validation context as well as
    # the draft. It is not an execution identity, receipt or authorization.
    context = {"manifest": manifest, "limits": asdict(limits),
               "capabilities": {key: asdict(capabilities[key]) for key in selected}}
    canonical = json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                           default=str).encode("utf-8")
    revisions = tuple((key, capabilities[key].revision) for key in selected)
    return ValidationResult(True, manifest, (), quote, hashlib.sha256(canonical).hexdigest(),
                            revisions, limits.version)
