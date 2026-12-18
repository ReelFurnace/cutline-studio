"""Versioned Omni REST contracts exercised only through offline transports.

There is deliberately no HTTP client, secret lookup or production enable switch.
The same scoped spending ledger is used by fixture qualification, so durable
dispatch/recovery tests cannot accidentally teach a second financial lifecycle.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from fractions import Fraction
import base64
import binascii
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Protocol
from urllib.parse import urlsplit

from ..admission import AuthorityUnavailable
from ..db import Conflict
from .assets import AssetStore
from .costing import BudgetLedger
from .execution import TrustedScope, canonical, digest_json
from .media_probe import probe_video
from .motion_capabilities import (
    ADAPTER_REVISION, API_REVISION, INTERACTIONS, REVISION as MOTION_REVISION,
    MODEL, ORIGIN, UNPRICED, VIDEO_OUTPUT_MICROUSD_PER_SECOND,
    WIRE_CAPABILITY_REVISION as CAPABILITY_REVISION, offline_rejection, prompt_rejection, snapshot as motion_snapshot,
)

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")
_RECEIPT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}\Z")
_FILE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_STATUSES = frozenset(("in_progress", "completed", "failed", "cancelled", "incomplete",
                       "requires_action", "requires_continuation"))
_TERMINAL = frozenset(("completed", "failed", "cancelled", "incomplete"))
_CONTRACT_HOLDS = frozenset(("MEDIA_IDENTITY_CHANGED", "MODEL_PIN_MISMATCH", "RECEIPT_MISMATCH",
                             "TERMINAL_STATE_CONFLICT", "ARTIFACT_REQUEST_MISMATCH"))
_SOURCES = (
    "https://aistudio.google.com/docs/omni",
    "https://aistudio.google.com/api-reference/interactions-api/create-interaction",
    "https://aistudio.google.com/docs/background-execution",
    "https://aistudio.google.com/api-reference/files",
)


class AdapterError(ValueError):
    def __init__(self, code, message="The provider contract needs review before continuing."):
        self.code = code
        super().__init__(message)


def _identity(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise AdapterError("INVALID_IDENTITY", "Use an opaque, bounded server-side identity.")
    return value


@dataclass(frozen=True)
class ProviderIdentity:
    scope: TrustedScope
    run_id: str
    execution_revision_id: str
    node_id: str
    attempt_id: str
    credential_version: str
    provider_account_id: str
    capability_revision: str = CAPABILITY_REVISION
    adapter_revision: str = ADAPTER_REVISION
    api_revision: str = API_REVISION
    model: str = MODEL

    def __post_init__(self):
        if not isinstance(self.scope, TrustedScope):
            raise AdapterError("INVALID_SCOPE")
        for name in ("run_id", "execution_revision_id", "node_id", "attempt_id",
                     "credential_version", "provider_account_id"):
            _identity(getattr(self, name))
        if (self.capability_revision, self.adapter_revision, self.api_revision, self.model) != (
                CAPABILITY_REVISION, ADAPTER_REVISION, API_REVISION, MODEL):
            raise AdapterError("UNSUPPORTED_PIN", "The model, API or capability revision is not supported by this adapter.")


@dataclass(frozen=True)
class PreparedRequest:
    identity: ProviderIdentity
    body_json: str = field(repr=False)
    digest: str
    motion_contract_revision: str | None = None

    @property
    def body(self):
        return json.loads(self.body_json)

    def content(self):
        return {"schema_version": "cutline.omni-request.v1" if self.motion_contract_revision is None
                else "cutline.omni-request.v2", "identity": asdict(self.identity),
                "method": "POST", "endpoint": INTERACTIONS,
                "headers": {"Api-Revision": API_REVISION, "Content-Type": "application/json"},
                "body": self.body, **({"motion_contract_revision": self.motion_contract_revision}
                                      if self.motion_contract_revision is not None else {})}

    def to_dict(self):
        """Private persistence contract; contains the user's prompt, never keys."""
        return {**self.content(), "digest": self.digest}

    def public(self):
        return {"schema_version": self.content()["schema_version"], "request_digest": self.digest,
                **({"motion_contract_revision": self.motion_contract_revision}
                   if self.motion_contract_revision is not None else {}),
                "model": self.identity.model, "api_revision": self.identity.api_revision,
                "capability_revision": self.identity.capability_revision,
                "adapter_revision": self.identity.adapter_revision,
                "mode": "text_to_video", "duration_seconds": int(self.body["response_format"]["duration"][:-1]),
                "dispatch_authorized": False, "production_qualified": False}

    def verify(self):
        if self.motion_contract_revision not in (None, MOTION_REVISION):
            raise AdapterError("UNSUPPORTED_PIN", "Restore compatible capability evidence for this saved request.")
        body = self.body
        if (body.keys() != {"model", "input", "response_format", "background", "store"}
                or body["model"] != MODEL or body["background"] is not True or body["store"] is not True):
            raise AdapterError("REQUEST_DRIFT")
        fmt = body["response_format"]
        if (not isinstance(fmt, dict) or fmt.keys() != {"type", "duration", "aspect_ratio", "resolution", "delivery"}
                or fmt["type"] != "video" or fmt["aspect_ratio"] != "9:16"
                or fmt["resolution"] != "720p" or fmt["delivery"] != "uri"
                or fmt["duration"] not in {f"{n}s" for n in range(3, 16)}):
            raise AdapterError("REQUEST_DRIFT")
        _prompt(body["input"])
        if not isinstance(self.digest, str) or not _DIGEST.fullmatch(self.digest) or self.digest != digest_json(self.content()):
            raise AdapterError("REQUEST_DIGEST_MISMATCH")
        return self

    @classmethod
    def from_dict(cls, data):
        try:
            if not isinstance(data, dict):
                raise ValueError()
            version = data.get("schema_version")
            fields = {"schema_version", "identity", "method", "endpoint", "headers", "body", "digest"}
            if version == "cutline.omni-request.v2":
                fields.add("motion_contract_revision")
            if version not in ("cutline.omni-request.v1", "cutline.omni-request.v2") or data.keys() != fields:
                raise ValueError()
            if version == "cutline.omni-request.v2" and data["motion_contract_revision"] != MOTION_REVISION:
                raise AdapterError("UNSUPPORTED_PIN", "Restore compatible capability evidence for this saved request.")
            if (data["method"] != "POST"
                    or data["endpoint"] != INTERACTIONS or data["headers"] != {"Api-Revision": API_REVISION, "Content-Type": "application/json"}):
                raise ValueError()
            pins = dict(data["identity"])
            pins["scope"] = TrustedScope(**pins["scope"])
            return cls(ProviderIdentity(**pins), canonical(data["body"]), data["digest"],
                       data.get("motion_contract_revision")).verify()
        except AdapterError as error:
            if error.code == "UNSUPPORTED_PIN":
                raise
            raise AdapterError("REQUEST_RECORD_INVALID") from None
        except (TypeError, ValueError, KeyError, AttributeError):
            raise AdapterError("REQUEST_RECORD_INVALID") from None


def _prompt(value):
    try:
        if (not isinstance(value, str) or not value.strip() or len(value) > 8192
                or len(value.encode("utf-8")) > 32768 or any(ord(c) < 32 and c not in "\n\t" for c in value)):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise AdapterError("INVALID_PROMPT", "Use a bounded text prompt with valid Unicode.") from None


def prepare_omni_request(spec, *, identity: ProviderIdentity) -> PreparedRequest:
    """Text-only new generation; unsupported modes cannot be activated by JSON."""
    if not isinstance(identity, ProviderIdentity):
        raise AdapterError("INVALID_IDENTITY")
    if not isinstance(spec, dict) or spec.keys() != {"mode", "prompt", "duration_seconds", "width", "height"}:
        raise AdapterError("REQUEST_FIELDS", "Use only the supported generation parameters.")
    if spec["mode"] != "text_to_video":
        error = offline_rejection(mode=spec["mode"], duration_seconds=None, width=None, height=None)
        raise AdapterError(error.code, error.message)
    error = prompt_rejection(spec["prompt"])
    if error is not None:
        raise AdapterError(error.code, error.message)
    error = offline_rejection(mode=spec["mode"], duration_seconds=spec["duration_seconds"],
                              width=spec["width"], height=spec["height"])
    if error is not None:
        raise AdapterError(error.code, error.message)
    body = {"model": identity.model, "input": spec["prompt"], "background": True, "store": True,
            "response_format": {"type": "video", "duration": f"{spec['duration_seconds']}s",
                                "aspect_ratio": "9:16", "resolution": "720p", "delivery": "uri"}}
    candidate = PreparedRequest(identity, canonical(body), "", MOTION_REVISION)
    return PreparedRequest(identity, candidate.body_json, digest_json(candidate.content()), MOTION_REVISION).verify()


def capability_report():
    return {"schema_version": "cutline.omni-capability.v1", "revision": CAPABILITY_REVISION,
            "adapter_revision": ADAPTER_REVISION, "model": MODEL, "endpoint": INTERACTIONS,
            "api_revision": API_REVISION, "checked_date": "2026-12-09", "evidence_sources": list(_SOURCES),
            "modes": {"text_to_video": {"documentation": "ready", "offline_contract": "ready", "minimum_seconds": 3,
                       "maximum_seconds": 15, "duration_step_seconds": 1, "size": [720, 1280], "references": 0},
                      **{mode: {"documentation": "ready", "offline_contract": "inconclusive", "hold": "MODE_UNIMPLEMENTED"}
                         for mode in ("reference_to_video", "first_last_frame", "edit", "extend")}},
            "account_access": "inconclusive", "api_revision_account_check": "inconclusive",
            "live_quality": "inconclusive", "complete_pricing": "inconclusive",
            "dispatch_authorized": False, "production_qualified": False,
            "motion_contract": motion_snapshot()}


def pricing_inputs(request):
    request.verify()
    seconds = int(request.body["response_format"]["duration"][:-1])
    return {"request_digest": request.digest, "requested_seconds": seconds, "final_trim_is_billing_basis": False,
            "known_video_output_microusd": seconds * VIDEO_OUTPUT_MICROUSD_PER_SECOND, "maximum_microusd": None, "complete": False,
            "missing": list(UNPRICED), "authorizes_dispatch": False}


@dataclass(frozen=True)
class PollPolicy:
    max_polls: int = 60
    max_file_polls: int = 12
    max_downloads: int = 3
    initial_delay_seconds: int = 5
    maximum_delay_seconds: int = 60
    deadline_seconds: int = 600
    timeout_seconds: int = 60
    max_media_bytes: int = 64 * 1024 * 1024
    max_json_bytes: int = 90 * 1024 * 1024

    def __post_init__(self):
        bounds = {"max_polls": 60, "max_file_polls": 12, "max_downloads": 3,
                  "initial_delay_seconds": 60, "maximum_delay_seconds": 60, "deadline_seconds": 600,
                  "timeout_seconds": 60, "max_media_bytes": 64*1024*1024, "max_json_bytes": 90*1024*1024}
        if any(type(getattr(self, k)) is not int or not 1 <= getattr(self, k) <= maximum for k, maximum in bounds.items()):
            raise ValueError("Provider workload limits must be bounded positive integers.")
        if self.initial_delay_seconds > self.maximum_delay_seconds:
            raise ValueError("Polling delay bounds are inconsistent.")


@dataclass(frozen=True)
class TransportRequest:
    method: str
    url: str
    headers: tuple[tuple[str, str], ...]
    body_json: str | None = field(repr=False)
    credential_version: str
    provider_account_id: str
    timeout_seconds: int
    maximum_bytes: int
    allow_redirects: bool = False


@dataclass(frozen=True)
class TransportResponse:
    status: int
    body: bytes = field(repr=False)
    headers: tuple[tuple[str, str], ...] = ()
    final_url: str | None = None


class OfflineTransport(Protocol):
    offline_fixture: bool
    def request(self, request: TransportRequest) -> TransportResponse: ...


def _json(raw, maximum):
    if not isinstance(raw, bytes) or len(raw) > maximum:
        raise AdapterError("RESPONSE_TOO_LARGE")
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError()
            value[key] = item
        return value
    def constant(_value):
        raise ValueError()
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
        stack = [(value, 0)]
        while stack:
            item, depth = stack.pop()
            if depth > 24:
                raise ValueError()
            if isinstance(item, dict):
                stack.extend((v, depth+1) for v in item.values())
            elif isinstance(item, list):
                stack.extend((v, depth+1) for v in item)
            elif isinstance(item, str):
                item.encode("utf-8")
            elif isinstance(item, float) and not math.isfinite(item):
                raise ValueError()
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise AdapterError("INVALID_RESPONSE_JSON") from None


def file_uri(value):
    """Return a canonical resource from a Files URI or its exact download form.

    The only accepted query is the documented ``:download?alt=media`` suffix;
    it is stripped before the Files readiness lookup. Arbitrary query strings,
    credentials, redirects and user hosts are never carried into transport.
    """
    if not isinstance(value, str) or len(value) > 512:
        raise AdapterError("UNSAFE_MEDIA_URI")
    if value.startswith("files/"):
        file_id = value[6:]
    else:
        parsed = urlsplit(value)
        if (parsed.scheme, parsed.netloc) != ("https", "generativelanguage.googleapis.com") or parsed.fragment:
            raise AdapterError("UNSAFE_MEDIA_URI")
        prefix = "/v1beta/files/"
        if not parsed.path.startswith(prefix):
            raise AdapterError("UNSAFE_MEDIA_URI")
        file_id = parsed.path[len(prefix):]
        if file_id.endswith(":download"):
            if parsed.query not in ("", "alt=media"):
                raise AdapterError("UNSAFE_MEDIA_URI")
            file_id = file_id[:-len(":download")]
        elif parsed.query:
            raise AdapterError("UNSAFE_MEDIA_URI")
    if not _FILE.fullmatch(file_id):
        raise AdapterError("UNSAFE_MEDIA_URI")
    return ORIGIN + "/v1beta/files/" + file_id


def _timestamp(value):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError()
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
        return int(parsed.timestamp() * 1000)
    except (ValueError, OverflowError):
        raise AdapterError("INVALID_RESPONSE_TIME") from None


@dataclass(frozen=True)
class Interaction:
    receipt: str
    status: str
    reported_model: str | None
    updated_ms: int | None
    locator: str | None
    media_bytes: bytes | None = field(repr=False)
    response_digest: str
    evidence_json: str


def _normalize_document(data, *, request, policy, response_digest, expected_receipt=None):
    known = {"id", "status", "model", "object", "created", "updated", "steps", "usage", "errors",
             "background", "store", "continuation_token"}
    if data.keys() - known:
        raise AdapterError("UNKNOWN_RESPONSE_FIELD")
    receipt, status = data.get("id"), data.get("status")
    if not isinstance(receipt, str) or not _RECEIPT.fullmatch(receipt):
        raise AdapterError("MISSING_RECEIPT")
    if expected_receipt is not None and receipt != expected_receipt:
        raise AdapterError("RECEIPT_MISMATCH")
    if not isinstance(status, str) or status not in _STATUSES:
        raise AdapterError("UNKNOWN_PROVIDER_STATUS")
    if data.get("object", "interaction") != "interaction":
        raise AdapterError("UNKNOWN_RESPONSE_OBJECT")
    model = data.get("model")
    if model is not None and model != request.identity.model:
        raise AdapterError("MODEL_PIN_MISMATCH")
    created_ms, updated_ms = _timestamp(data.get("created")), _timestamp(data.get("updated"))
    if created_ms is not None and updated_ms is not None and updated_ms < created_ms:
        raise AdapterError("INVALID_RESPONSE_TIME")
    for key in ("background", "store"):
        if key in data and data[key] is not True:
            raise AdapterError("RESPONSE_SETTING_DRIFT")
    usage = data.get("usage", {})
    counts = {"initial_input_tokens", "total_input_tokens", "total_output_tokens", "total_thought_tokens",
              "total_cached_tokens", "total_tool_use_tokens", "total_tokens"}
    modalities = {"input_tokens_by_modality", "cached_tokens_by_modality", "output_tokens_by_modality", "tool_use_tokens_by_modality"}
    if not isinstance(usage, dict) or usage.keys() - (counts | modalities):
        raise AdapterError("USAGE_CONTRACT_DRIFT")
    for key, value in usage.items():
        if key in counts:
            if type(value) is not int or not 0 <= value <= 10**12:
                raise AdapterError("INVALID_USAGE")
        else:
            if not isinstance(value, list) or len(value) > 8:
                raise AdapterError("INVALID_USAGE")
            for item in value:
                if (not isinstance(item, dict) or item.keys() != {"modality", "tokens"}
                        or item["modality"] not in ("text", "image", "video", "audio", "document")
                        or type(item["tokens"]) is not int or not 0 <= item["tokens"] <= 10**12):
                    raise AdapterError("INVALID_USAGE")
    errors = data.get("errors", [])
    if not isinstance(errors, list) or len(errors) > 16:
        raise AdapterError("ERROR_CONTRACT_DRIFT")
    error_evidence = []
    for error in errors:
        if not isinstance(error, dict) or error.keys() - {"code", "message"}:
            raise AdapterError("ERROR_CONTRACT_DRIFT")
        if any(not isinstance(v, str) or len(v) > 2000 for v in error.values()):
            raise AdapterError("ERROR_CONTRACT_DRIFT")
        code = error.get("code", "")
        error_evidence.append({"code": code if re.fullmatch(r"[A-Z_]{1,64}", code) else "unclassified",
                               "evidence_digest": digest_json(error)})
    steps = data.get("steps", [])
    if not isinstance(steps, list) or len(steps) > 64:
        raise AdapterError("STEP_CONTRACT_DRIFT")
    videos = []
    for step in steps:
        if (not isinstance(step, dict) or step.keys() - {"type", "content", "id"}
                or step.get("type") not in ("user_input", "thought", "model_output")):
            raise AdapterError("STEP_CONTRACT_DRIFT")
        content = step.get("content")
        if not isinstance(content, list) or len(content) > 32:
            raise AdapterError("CONTENT_CONTRACT_DRIFT")
        for part in content:
            if not isinstance(part, dict):
                raise AdapterError("CONTENT_CONTRACT_DRIFT")
            kind = part.get("type")
            if kind in ("text", "thought"):
                if (part.keys() - {"type", "text", "signature"} or not isinstance(part.get("text"), str)
                        or len(part["text"]) > 65536):
                    raise AdapterError("CONTENT_CONTRACT_DRIFT")
            elif kind == "video" and step["type"] == "model_output":
                if (part.keys() - {"type", "data", "uri", "mime_type", "resolution", "name"}
                        or part.get("mime_type") != "video/mp4"):
                    raise AdapterError("VIDEO_CONTRACT_DRIFT")
                if "resolution" in part and part["resolution"] not in ("low", "medium", "high", "ultra_high"):
                    raise AdapterError("VIDEO_CONTRACT_DRIFT")
                if "name" in part and (not isinstance(part["name"], str) or len(part["name"]) > 200):
                    raise AdapterError("VIDEO_CONTRACT_DRIFT")
                videos.append(part)
            else:
                raise AdapterError("CONTENT_CONTRACT_DRIFT")
    if len(videos) > 1:
        raise AdapterError("AMBIGUOUS_MEDIA_RESULT")
    if status == "completed" and not videos:
        raise AdapterError("MEDIA_RESULT_MISSING")
    locator, media = None, None
    if videos:
        video = videos[0]
        if "uri" in video:
            locator = file_uri(video["uri"])
        if "data" in video:
            encoded = video["data"]
            if not isinstance(encoded, str) or len(encoded) > ((policy.max_media_bytes + 2) // 3) * 4:
                raise AdapterError("MEDIA_TOO_LARGE")
            try:
                decoded = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                raise AdapterError("INVALID_MEDIA_BASE64") from None
            if not 16 <= len(decoded) <= policy.max_media_bytes:
                raise AdapterError("INVALID_MEDIA_SIZE")
            if status == "completed":
                media = decoded
        if status == "completed" and media is None and locator is None:
            raise AdapterError("MEDIA_RESULT_MISSING")
    evidence = {"schema_version": "cutline.omni-response.v1", "receipt": receipt, "status": status,
                "reported_model": model, "updated_ms": updated_ms, "locator": locator,
                "media_sha256": hashlib.sha256(media).hexdigest() if media else None,
                "media_size": len(media) if media else None, "usage": usage, "errors": error_evidence,
                "raw_response_digest": response_digest, "financial_outcome": "unknown", "creative_quality": "inconclusive"}
    return Interaction(receipt, status, model, updated_ms, locator, media, response_digest, canonical(evidence))


def normalize_interaction(raw, *, request: PreparedRequest, expected_receipt=None, policy=PollPolicy()):
    request.verify()
    data = _json(raw, policy.max_json_bytes)
    return _normalize_document(data, request=request, policy=policy,
                               response_digest=hashlib.sha256(raw).hexdigest(), expected_receipt=expected_receipt)


def normalize_file(raw, *, locator, policy=PollPolicy()):
    locator = file_uri(locator)
    data = _json(raw, min(policy.max_json_bytes, 65536))
    known = {"name", "displayName", "mimeType", "sizeBytes", "createTime", "updateTime", "expirationTime",
             "sha256Hash", "uri", "downloadUri", "state", "source", "error", "videoMetadata"}
    if data.keys() - known or data.get("name") != "files/" + locator.rsplit("/", 1)[1]:
        raise AdapterError("FILE_IDENTITY_MISMATCH")
    state = data.get("state", "STATE_UNSPECIFIED")
    if state not in ("STATE_UNSPECIFIED", "PROCESSING", "ACTIVE", "FAILED"):
        raise AdapterError("UNKNOWN_FILE_STATE")
    if "uri" in data and file_uri(data["uri"]) != locator:
        raise AdapterError("FILE_IDENTITY_MISMATCH")
    # The adapter constructs the documented canonical download route; it never
    # follows a provider-supplied signed downloadUri or redirect.
    if "downloadUri" in data:
        expected = locator + ":download?alt=media"
        if data["downloadUri"] not in (expected, locator + ":download"):
            raise AdapterError("UNSAFE_DOWNLOAD_URI")
    if "mimeType" in data and data["mimeType"] != "video/mp4":
        raise AdapterError("UNSUPPORTED_FILE_TYPE")
    size = None
    if "sizeBytes" in data:
        value = data["sizeBytes"]
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}", value):
            raise AdapterError("INVALID_FILE_SIZE")
        size = int(value)
        if not 16 <= size <= policy.max_media_bytes:
            raise AdapterError("MEDIA_TOO_LARGE")
    expected_hash = None
    if "sha256Hash" in data:
        value = data["sha256Hash"]
        if not isinstance(value, str) or len(value) > 64:
            raise AdapterError("INVALID_FILE_HASH")
        if _DIGEST.fullmatch(value):
            expected_hash = value
        else:
            try:
                decoded = base64.b64decode(value, validate=True)
                if len(decoded) != 32:
                    raise ValueError()
                expected_hash = decoded.hex()
            except (ValueError, binascii.Error):
                raise AdapterError("INVALID_FILE_HASH") from None
    if state == "ACTIVE" and data.get("mimeType") != "video/mp4":
        raise AdapterError("UNSUPPORTED_FILE_TYPE")
    return {"state": state, "locator": locator, "size_bytes": size, "sha256": expected_hash,
            "response_digest": hashlib.sha256(raw).hexdigest()}


class ProviderJournal:
    """Private transport evidence; all money remains in the existing ledger."""
    def __init__(self, store, ledger: BudgetLedger):
        self.store, self.ledger = store, ledger
        self.scope = f"{store.scope.account_id}/{store.scope.workspace_id}"
        if ledger.store.db != store.legacy.db or ledger.scope != self.scope:
            raise Conflict("The provider journal and ledger must use the same authenticated workspace.")
        with store.tx() as cx:
            cx.execute("""CREATE TABLE IF NOT EXISTS v3_provider_attempts (
                attempt_id TEXT PRIMARY KEY REFERENCES v3_spend_reservations(attempt_id),
                request_digest TEXT NOT NULL, request_json TEXT NOT NULL,
                phase TEXT NOT NULL CHECK(phase IN ('prepared','dispatching','accepted','completed','failed','cancelled','uncertain','hold','downloaded','rejected')),
                provider_status TEXT, receipt TEXT,
                dispatch_count INTEGER NOT NULL DEFAULT 0 CHECK(dispatch_count BETWEEN 0 AND 1),
                initial_locator TEXT, latest_locator TEXT, media_sha256 TEXT, observation_json TEXT,
                updated_ms INTEGER, asset_revision_id TEXT REFERENCES v3_assets(revision_id),
                poll_count INTEGER NOT NULL DEFAULT 0, file_poll_count INTEGER NOT NULL DEFAULT 0,
                download_count INTEGER NOT NULL DEFAULT 0, cancel_count INTEGER NOT NULL DEFAULT 0,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                next_poll_at REAL NOT NULL DEFAULT 0, next_file_at REAL NOT NULL DEFAULT 0,
                next_download_at REAL NOT NULL DEFAULT 0, deadline_at REAL,
                contract_hold INTEGER NOT NULL DEFAULT 0 CHECK(contract_hold IN (0,1)),
                error_code TEXT, created INTEGER NOT NULL DEFAULT(unixepoch()),
                updated INTEGER NOT NULL DEFAULT(unixepoch()))""")
            cx.execute("""CREATE TABLE IF NOT EXISTS v3_provider_events (
                id INTEGER PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES v3_provider_attempts(attempt_id),
                kind TEXT NOT NULL, evidence_json TEXT NOT NULL,
                created INTEGER NOT NULL DEFAULT(unixepoch()))""")
            cx.execute("CREATE TRIGGER IF NOT EXISTS v3_provider_identity_immutable BEFORE UPDATE OF "
                       "attempt_id,request_digest,request_json,created ON v3_provider_attempts "
                       "BEGIN SELECT RAISE(ABORT,'Provider request identity is immutable'); END")
            cx.execute("CREATE TRIGGER IF NOT EXISTS v3_provider_receipt_immutable BEFORE UPDATE OF receipt ON v3_provider_attempts "
                       "WHEN OLD.receipt IS NOT NULL AND NEW.receipt IS NOT OLD.receipt "
                       "BEGIN SELECT RAISE(ABORT,'Provider receipt identity is immutable'); END")
            for action in ("UPDATE", "DELETE"):
                cx.execute(f"CREATE TRIGGER IF NOT EXISTS v3_provider_events_no_{action.lower()} BEFORE {action} ON v3_provider_events "
                           "BEGIN SELECT RAISE(ABORT,'Provider evidence is immutable'); END")

    @contextmanager
    def guard(self):
        fd = os.open(self.store.root / "v3-provider.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AdapterError("PROVIDER_WORK_BUSY") from None
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _event(cx, attempt_id, kind, evidence):
        cx.execute("INSERT INTO v3_provider_events(attempt_id,kind,evidence_json) VALUES (?,?,?)",
                   (attempt_id, kind, canonical(evidence)))

    def _budget(self, request):
        request.verify()
        if request.identity.scope != self.store.scope:
            raise Conflict("The provider request is unavailable in this workspace.")
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT * FROM v3_spend_reservations WHERE attempt_id=? AND scope=?",
                             (request.identity.attempt_id, self.scope)).fetchone()
        if row is None:
            raise Conflict("An exact scoped reservation is required before provider dispatch.")
        pins = request.identity
        if (row["run_id"], row["revision_id"], row["request_digest"], row["credential_version"], row["provider_model"]) != (
                pins.run_id, pins.execution_revision_id, request.digest, pins.credential_version, pins.model):
            raise Conflict("The reservation does not match the immutable provider request.")
        return dict(row)

    def prepare(self, request):
        self._budget(request)
        with self.store.tx() as cx:
            self._prepare(cx, request)
        return self.public(request.identity.attempt_id)

    def _prepare(self, cx, request):
        aid = request.identity.attempt_id
        existing = cx.execute("SELECT request_digest FROM v3_provider_attempts WHERE attempt_id=?", (aid,)).fetchone()
        if existing and existing[0] != request.digest:
            raise Conflict("The provider attempt already identifies another request.")
        if not existing:
            cx.execute("INSERT INTO v3_provider_attempts(attempt_id,request_digest,request_json,phase) VALUES (?,?,?,'prepared')",
                       (aid, request.digest, canonical(request.to_dict())))
            self._event(cx, aid, "prepared", {"request_digest": request.digest, "transport": "offline_fixture"})

    def _row(self, attempt_id):
        _identity(attempt_id)
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT p.* FROM v3_provider_attempts p JOIN v3_spend_reservations s "
                             "ON p.attempt_id=s.attempt_id WHERE p.attempt_id=? AND s.scope=?", (attempt_id, self.scope)).fetchone()
        if row is None:
            raise Conflict("The provider attempt is unavailable in this workspace.")
        return dict(row)

    def request(self, attempt_id):
        row = self._row(attempt_id)
        request = PreparedRequest.from_dict(json.loads(row["request_json"]))
        if request.digest != row["request_digest"] or request.identity.scope != self.store.scope:
            raise AdapterError("REQUEST_RECORD_INVALID")
        return request

    def public(self, attempt_id):
        row = self._row(attempt_id)
        with self.store.tx(False) as cx:
            events = [dict(e) for e in cx.execute("SELECT kind,evidence_json,created FROM v3_provider_events WHERE attempt_id=? ORDER BY id", (attempt_id,))]
        return {"schema_version": "cutline.provider-attempt.v1", "attempt_id": attempt_id,
                "request_digest": row["request_digest"], "phase": row["phase"], "provider_status": row["provider_status"],
                "has_receipt": row["receipt"] is not None, "asset_revision_id": row["asset_revision_id"],
                "dispatch_count": row["dispatch_count"], "poll_count": row["poll_count"],
                "file_poll_count": row["file_poll_count"], "download_count": row["download_count"],
                "cancel_requested": bool(row["cancel_requested"]), "contract_review_required": bool(row["contract_hold"]),
                "error_code": row["error_code"],
                "financial": self.ledger.inspect(attempt_id), "event_count": len(events),
                "transport": "offline_fixture", "creative_quality": "inconclusive", "production_qualified": False}

    def dispatching(self, attempt_id, now, policy):
        with self.store.tx() as cx:
            self._dispatching(cx, attempt_id, now, policy)

    def _dispatching(self, cx, attempt_id, now, policy):
        changed = cx.execute("UPDATE v3_provider_attempts SET phase='dispatching',dispatch_count=1,deadline_at=?,"
                             "error_code=NULL,updated=unixepoch() WHERE attempt_id=? AND dispatch_count=0 AND cancel_requested=0",
                             (now + policy.deadline_seconds, attempt_id)).rowcount
        if changed != 1:
            raise Conflict("This attempt cannot acquire a second submission.")
        self._event(cx, attempt_id, "dispatching", {"transport": "offline_fixture", "request_creates": 1})

    def _record_receipt(self, cx, attempt_id, receipt, response_digest, *, first):
        self._event(cx, attempt_id, "receipt", {"response_digest": response_digest,
                    "receipt_digest": hashlib.sha256(receipt.encode()).hexdigest()})

    def acknowledge(self, attempt_id, receipt, response_digest):
        if not isinstance(receipt, str) or not _RECEIPT.fullmatch(receipt):
            raise AdapterError("MISSING_RECEIPT")
        self._row(attempt_id)  # verify the workspace before entering the writer
        with self.store.tx() as cx:
            previous = cx.execute("SELECT receipt FROM v3_provider_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if previous is None or (previous[0] is not None and previous[0] != receipt):
                raise AdapterError("RECEIPT_MISMATCH")
            cx.execute("UPDATE v3_provider_attempts SET receipt=coalesce(receipt,?),phase=CASE WHEN phase='dispatching' THEN 'accepted' ELSE phase END,"
                       "updated=unixepoch() WHERE attempt_id=?", (receipt, attempt_id))
            self._record_receipt(cx, attempt_id, receipt, response_digest, first=previous[0] is None)
        budget = self._budget(self.request(attempt_id))
        if budget["state"] in ("dispatching", "uncertain"):
            self.ledger.record_outcome(attempt_id, state="accepted", receipt_ref=receipt)
        elif budget["state"] == "accepted" and budget["receipt_ref"] != receipt:
            raise Conflict("The ledger retains a different original receipt.")

    def problem(self, attempt_id, code, *, uncertain=False, rejected=False):
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", code):
            code = "TRANSPORT_CONTRACT_ERROR"
        row = self._row(attempt_id)
        phase = "rejected" if rejected and row["receipt"] is None else "uncertain" if uncertain and row["receipt"] is None else "hold"
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_provider_attempts SET phase=?,error_code=?,contract_hold=max(contract_hold,?),updated=unixepoch() WHERE attempt_id=?",
                       (phase, code, int(code in _CONTRACT_HOLDS), attempt_id))
            self._event(cx, attempt_id, "hold", {"code": code, "financial_outcome": "unknown"})
        budget = self._budget(self.request(attempt_id))
        if uncertain and row["receipt"] is None and budget["state"] == "dispatching":
            self.ledger.record_outcome(attempt_id, state="uncertain")

    def observe(self, attempt_id, result):
        row = self._row(attempt_id)
        if row["receipt"] != result.receipt:
            raise AdapterError("RECEIPT_MISMATCH")
        if row["contract_hold"]:
            raise AdapterError("CONTRACT_REVIEW_REQUIRED")
        old, new = row["provider_status"], result.status
        observed_hash = json.loads(result.evidence_json).get("media_sha256")
        if ((result.locator is not None and row["initial_locator"] is not None
             and result.locator != row["initial_locator"])
                or (observed_hash is not None and row["media_sha256"] is not None
                    and observed_hash != row["media_sha256"])):
            self.problem(attempt_id, "MEDIA_IDENTITY_CHANGED")
            return False
        stale = ((row["updated_ms"] is not None and result.updated_ms is not None and result.updated_ms < row["updated_ms"])
                 or (old in _TERMINAL and new not in _TERMINAL))
        if stale:
            with self.store.tx() as cx:
                self._event(cx, attempt_id, "stale_response", {"response_digest": result.response_digest})
            return False
        if old in _TERMINAL and new in _TERMINAL and old != new:
            self.problem(attempt_id, "TERMINAL_STATE_CONFLICT")
            return False
        phase = {"in_progress": "accepted", "completed": "completed", "failed": "failed", "cancelled": "cancelled"}.get(new, "hold")
        error = "INCOMPLETE_RESULT" if new == "incomplete" else "UNSUPPORTED_CONTINUATION" if new.startswith("requires_") else None
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_provider_attempts SET phase=?,provider_status=?,initial_locator=coalesce(initial_locator,?),"
                       "latest_locator=coalesce(?,latest_locator),media_sha256=coalesce(media_sha256,?),observation_json=?,updated_ms=coalesce(?,updated_ms),"
                       "error_code=?,updated=unixepoch() WHERE attempt_id=?",
                       (phase, new, result.locator, result.locator, observed_hash, result.evidence_json, result.updated_ms, error, attempt_id))
            self._event(cx, attempt_id, "observed", json.loads(result.evidence_json))
        return True

    def _permit_read(self, cx, attempt_id, operation):
        pass  # The standalone fixture has no graph stop gate.

    def read_intent(self, attempt_id, operation, now, policy):
        columns = {"poll": ("poll_count", "next_poll_at", policy.max_polls),
                   "file": ("file_poll_count", "next_file_at", policy.max_file_polls),
                   "download": ("download_count", "next_download_at", policy.max_downloads)}
        count, next_at, maximum = columns[operation]
        row = self._row(attempt_id)
        if row["deadline_at"] is None or now >= row["deadline_at"]:
            raise AdapterError("OPERATION_DEADLINE", "The accepted operation exceeded its read budget; retain its receipt for reconciliation.")
        if row[count] >= maximum:
            raise AdapterError("READ_LIMIT_REACHED")
        if now < row[next_at]:
            raise AdapterError("POLL_BACKOFF", "The original operation is waiting for its bounded next poll.")
        delay = min(policy.maximum_delay_seconds, policy.initial_delay_seconds * (2 ** min(row[count], 6)))
        with self.store.tx() as cx:
            self._permit_read(cx, attempt_id, operation)
            cx.execute(f"UPDATE v3_provider_attempts SET {count}={count}+1,{next_at}=?,updated=unixepoch() WHERE attempt_id=?",
                       (now + delay, attempt_id))
            self._event(cx, attempt_id, "read_intent", {"operation": operation, "number": row[count]+1})

    def schedule(self, attempt_id, operation, next_at):
        column = {"poll": "next_poll_at", "file": "next_file_at", "download": "next_download_at"}[operation]
        with self.store.tx() as cx:
            cx.execute(f"UPDATE v3_provider_attempts SET {column}=max({column},?) WHERE attempt_id=?", (next_at, attempt_id))

    def _matches_producer(self, asset, attempt_id):
        return asset.producer_node_id == "provider:" + attempt_id

    def complete_asset(self, attempt_id, asset_revision_id):
        row = self._row(attempt_id)
        if row["contract_hold"]:
            raise AdapterError("CONTRACT_REVIEW_REQUIRED")
        if row["provider_status"] != "completed" or row["receipt"] is None:
            raise AdapterError("INTERACTION_NOT_COMPLETE")
        asset = AssetStore(self.store).get(asset_revision_id)
        AssetStore(self.store).path(asset, verify=True)
        request = self.request(attempt_id)
        if (asset.kind != "video" or asset.provenance != "synthetic_offline"
                or not self._matches_producer(asset, attempt_id)
                or asset.metadata.get("provider_request_digest") != row["request_digest"]
                or asset.metadata.get("provider_attempt_id") != attempt_id
                or asset.metadata.get("provider_model") != request.identity.model
                or asset.metadata.get("adapter_revision") != ADAPTER_REVISION
                or (row["media_sha256"] is not None and asset.sha256 != row["media_sha256"])):
            raise AdapterError("ARTIFACT_REQUEST_MISMATCH")
        if row["asset_revision_id"] is not None:
            if row["asset_revision_id"] != asset_revision_id:
                raise AdapterError("IMMUTABLE_RESULT_CONFLICT")
            return
        with self.store.tx() as cx:
            changed = cx.execute("UPDATE v3_provider_attempts SET phase='downloaded',asset_revision_id=?,"
                                 "media_sha256=coalesce(media_sha256,?),error_code=NULL,updated=unixepoch() "
                                 "WHERE attempt_id=? AND asset_revision_id IS NULL",
                                 (asset_revision_id, asset.sha256, attempt_id)).rowcount
            if not changed:
                saved = cx.execute("SELECT asset_revision_id FROM v3_provider_attempts WHERE attempt_id=?",
                                   (attempt_id,)).fetchone()
                if saved is None or saved[0] != asset_revision_id:
                    raise AdapterError("IMMUTABLE_RESULT_CONFLICT")
                return
            self._event(cx, attempt_id, "asset_saved", {"asset_revision_id": asset_revision_id, "sha256": asset.sha256,
                                                       "size_bytes": asset.size_bytes, "creative_quality": "inconclusive"})


class OmniAdapter:
    """Bounded explicit offline operations; no automatic POST retry.

    Download may perform a status poll, Files readiness lookup and media GET.
    Every read has a durable counter and backoff before the injected transport.
    """
    def __init__(self, journal: ProviderJournal, *, transport: OfflineTransport,
                 credential_version: str | None, provider_account_id: str,
                 policy=PollPolicy(), clock=time.time):
        if getattr(transport, "offline_fixture", None) is not True:
            raise AdapterError("LIVE_TRANSPORT_DISABLED", "Only an explicitly injected offline fixture transport is supported.")
        self.journal, self.transport = journal, transport
        self.credential_version, self.provider_account_id = credential_version, _identity(provider_account_id)
        self.policy, self.clock = policy, clock
        self.assets = AssetStore(journal.store)
        self._results = {}

    def prepare(self, request):
        return self.journal.prepare(request)

    def _check_pin(self, request):
        request.verify()
        if self.credential_version is None:
            raise AdapterError("ORIGINAL_CREDENTIAL_UNAVAILABLE")
        if self.credential_version != request.identity.credential_version:
            raise AdapterError("CREDENTIAL_PIN_MISMATCH")
        if self.provider_account_id != request.identity.provider_account_id:
            raise AdapterError("PROVIDER_ACCOUNT_MISMATCH")

    def _pins(self, request):
        self._check_pin(request)
        self.journal._budget(request)

    def _before_io(self, request, operation):
        pass  # The standalone fixture has no shared worker authority.

    def _call(self, request, method, url, *, body=None, media=False):
        self._pins(request)
        limit = self.policy.max_media_bytes if media else self.policy.max_json_bytes
        call = TransportRequest(method, url, (("Api-Revision", request.identity.api_revision),
            ("Content-Type", "application/json"), ("Accept", "video/mp4" if media else "application/json")),
            canonical(body) if body is not None else None, request.identity.credential_version,
            request.identity.provider_account_id, self.policy.timeout_seconds, limit, False)
        try:
            response = self.transport.request(call)
        except AuthorityUnavailable:
            raise
        except Exception:
            raise AdapterError("TRANSPORT_OUTCOME_UNKNOWN") from None
        if (not isinstance(response, TransportResponse) or type(response.status) is not int
                or not 100 <= response.status <= 599 or not isinstance(response.body, bytes)):
            raise AdapterError("INVALID_TRANSPORT_RESPONSE")
        if len(response.body) > limit:
            raise AdapterError("RESPONSE_TOO_LARGE")
        if response.final_url is not None and response.final_url != url:
            raise AdapterError("UNSAFE_REDIRECT")
        if 300 <= response.status <= 399:
            raise AdapterError("UNSAFE_REDIRECT")
        if not isinstance(response.headers, tuple) or len(response.headers) > 32:
            raise AdapterError("INVALID_RESPONSE_HEADERS")
        headers = {}
        for pair in response.headers:
            if (not isinstance(pair, tuple) or len(pair) != 2 or any(not isinstance(v, str) for v in pair)
                    or not re.fullmatch(r"[A-Za-z0-9-]{1,100}", pair[0]) or len(pair[1]) > 2048
                    or any(c in pair[1] for c in "\r\n") or pair[0].lower() in headers):
                raise AdapterError("INVALID_RESPONSE_HEADERS")
            headers[pair[0].lower()] = pair[1]
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if response.status == 200 and content_type and content_type not in (
                ("video/mp4", "application/octet-stream") if media else ("application/json",)):
            raise AdapterError("UNSUPPORTED_RESPONSE_TYPE")
        return response

    def _http(self, attempt_id, response, *, operation, create=False):
        if response.status == 200:
            return True
        code = ("HTTP_RATE_LIMIT" if response.status == 429 else
                "BILLING_REJECTED" if response.status == 402 else
                "FILE_EXPIRED" if operation in ("file", "download") and response.status in (404, 410) else
                "RECEIPT_UNAVAILABLE" if operation == "poll" and response.status in (404, 410) else
                "HTTP_REJECTED" if 400 <= response.status <= 499 else "HTTP_SERVER_ERROR")
        with self.journal.store.tx() as cx:
            self.journal._event(cx, attempt_id, "http_failure", {"operation": operation, "http_status": response.status,
                "response_digest": hashlib.sha256(response.body).hexdigest()})
        self.journal.problem(attempt_id, code, uncertain=create, rejected=create and 400 <= response.status <= 499)
        if response.status == 429 and operation in ("poll", "file", "download"):
            retry = dict((k.lower(), v) for k, v in response.headers).get("retry-after", "")
            if re.fullmatch(r"[0-9]{1,8}", retry):
                delay = min(self.policy.maximum_delay_seconds, max(self.policy.initial_delay_seconds, int(retry)))
                self.journal.schedule(attempt_id, operation, self.clock() + delay)
        return False

    def _consume(self, attempt_id, request, response):
        data = _json(response.body, self.policy.max_json_bytes)
        row = self.journal._row(attempt_id)
        expected = row["receipt"]
        receipt = data.get("id")
        if not isinstance(receipt, str) or not _RECEIPT.fullmatch(receipt):
            raise AdapterError("MISSING_RECEIPT")
        if expected is not None and receipt != expected:
            raise AdapterError("RECEIPT_MISMATCH")
        # Preserve the operation ID before stricter media/enum parsing. Drift
        # cannot erase an accepted receipt and accidentally make POST retryable.
        self.journal.acknowledge(attempt_id, receipt, hashlib.sha256(response.body).hexdigest())
        locators = []
        if isinstance(data.get("steps"), list) and len(data["steps"]) <= 64:
            for step in data["steps"]:
                if isinstance(step, dict) and step.get("type") == "model_output" and isinstance(step.get("content"), list):
                    for item in step["content"][:32]:
                        if isinstance(item, dict) and item.get("type") == "video" and "uri" in item:
                            try:
                                locators.append(file_uri(item["uri"]))
                            except AdapterError:
                                pass
        if len(set(locators)) == 1:
            with self.journal.store.tx() as cx:
                cx.execute("UPDATE v3_provider_attempts SET initial_locator=coalesce(initial_locator,?) WHERE attempt_id=?", (locators[0], attempt_id))
        result = _normalize_document(data, request=request, policy=self.policy,
                    response_digest=hashlib.sha256(response.body).hexdigest(), expected_receipt=receipt)
        if self.journal.observe(attempt_id, result) and result.media_bytes:
            # Bound aggregate retained bytes when one adapter serves many
            # attempts. Receipt/hash/locator evidence survives eviction, and a
            # permitted GET can recover that attempt without another create.
            self._results.clear()
            self._results[attempt_id] = result

    def submit(self, attempt_id):
        with self.journal.guard():
            request, row = self.journal.request(attempt_id), self.journal._row(attempt_id)
            if row["cancel_requested"]:
                return self.journal.public(attempt_id)
            if row["dispatch_count"]:
                if row["phase"] == "dispatching":
                    self.journal.problem(attempt_id, "DISPATCH_UNCERTAIN", uncertain=True)
                return self.journal.public(attempt_id)
            try:
                self._pins(request)
                if not self.journal.ledger.mark_dispatching(attempt_id):
                    self.journal.problem(attempt_id, "DISPATCH_UNCERTAIN", uncertain=True)
                    return self.journal.public(attempt_id)
                self.journal.dispatching(attempt_id, self.clock(), self.policy)
                self._send_opened(request)
            except AuthorityUnavailable:
                raise
            except (AdapterError, Conflict) as error:
                self.journal.problem(attempt_id, getattr(error, "code", "RESERVATION_UNAVAILABLE"),
                                     uncertain=self.journal._row(attempt_id)["dispatch_count"] > 0)
            return self.journal.public(attempt_id)

    def _send_opened(self, request):
        # Private continuation: only the caller that JUST committed a new
        # intent may enter. Saved intent/receipt rows never grant this call.
        attempt_id = request.identity.attempt_id
        self._before_io(request, "submit")
        response = self._call(request, "POST", INTERACTIONS, body=request.body)
        if self._http(attempt_id, response, operation="submit", create=True):
            self._consume(attempt_id, request, response)
        self.journal.schedule(attempt_id, "poll", self.clock() + self.policy.initial_delay_seconds)

    def _poll(self, attempt_id, request):
        row = self.journal._row(attempt_id)
        if row["asset_revision_id"]:
            self.assets.path(self.assets.get(row["asset_revision_id"]), verify=True)
            return
        if not row["receipt"]:
            raise AdapterError("RECEIPT_REQUIRED", "An uncertain submission cannot be replayed. Reconcile its original attempt.")
        if row["provider_status"] in ("failed", "cancelled", "incomplete"):
            return
        self._pins(request)
        self._before_io(request, "poll")
        self.journal.read_intent(attempt_id, "poll", self.clock(), self.policy)
        response = self._call(request, "GET", INTERACTIONS + "/" + row["receipt"])
        if self._http(attempt_id, response, operation="poll"):
            self._consume(attempt_id, request, response)

    def poll(self, attempt_id):
        with self.journal.guard():
            request = self.journal.request(attempt_id)
            try:
                self._poll(attempt_id, request)
            except AuthorityUnavailable:
                raise
            except (AdapterError, Conflict) as error:
                if getattr(error, "code", None) not in ("POLL_BACKOFF", "LOCAL_CANCELLED"):
                    self.journal.problem(attempt_id, getattr(error, "code", "ARTIFACT_UNAVAILABLE"))
            return self.journal.public(attempt_id)

    def _asset_binding(self, attempt_id):
        return ("provider_" + hashlib.sha256(attempt_id.encode()).hexdigest()[:24],
                "provider:" + attempt_id, None)

    def _saved_result(self, attempt_id, request):
        row = self.journal._row(attempt_id)
        if row["asset_revision_id"]:
            return self.assets.get(row["asset_revision_id"])
        # Recover a fully ingested result when a crash interrupted the following
        # journal commit. No second GET or create is required.
        _, producer, graph_attempt = self._asset_binding(attempt_id)
        with self.journal.store.tx(False) as cx:
            found = cx.execute("SELECT revision_id,metadata_json FROM v3_assets WHERE producer_node_id=? "
                               "AND producer_attempt_id IS ? AND kind='video' ORDER BY rowid",
                               (producer, graph_attempt)).fetchall()
        for item in found:
            metadata = json.loads(item["metadata_json"])
            if metadata.get("provider_request_digest") == request.digest:
                return self.assets.get(item["revision_id"])
        return None

    def _save_media(self, attempt_id, request, raw, *, expected_size=None, expected_hash=None):
        if not isinstance(raw, bytes) or not 16 <= len(raw) <= self.policy.max_media_bytes:
            raise AdapterError("INVALID_MEDIA_SIZE")
        digest = hashlib.sha256(raw).hexdigest()
        if expected_size is not None and len(raw) != expected_size:
            raise AdapterError("MEDIA_SIZE_MISMATCH")
        if expected_hash is not None and digest != expected_hash:
            raise AdapterError("MEDIA_HASH_MISMATCH")
        with tempfile.TemporaryDirectory(prefix="provider-", dir=self.assets.private_directory("work")) as temporary:
            from .media_probe import disk_preflight
            directory = Path(temporary)
            # Input, immutable copy and publication temporary can coexist.
            disk_preflight(directory, required_bytes=len(raw) * 3)
            if len(raw) * 3 > 192 * 1024 * 1024:
                raise AdapterError("MEDIA_TOO_LARGE")
            path = directory / "result.mp4"
            path.write_bytes(raw)
            metadata = probe_video(path)
            seconds = int(request.body["response_format"]["duration"][:-1])
            duration = Fraction(metadata["duration_num"], metadata["duration_den"])
            if (metadata["width"], metadata["height"], metadata["fps_num"], metadata["fps_den"]) != (720, 1280, 24, 1):
                raise AdapterError("OUTPUT_PROFILE_MISMATCH")
            if abs(duration - seconds) > Fraction(1, 24):
                raise AdapterError("OUTPUT_DURATION_MISMATCH")
            metadata.update(provider_request_digest=request.digest, provider_attempt_id=attempt_id,
                            provider_model=request.identity.model, adapter_revision=ADAPTER_REVISION,
                            fixture_provenance="synthetic_offline", creative_quality="inconclusive")
            asset_id, producer, graph_attempt = self._asset_binding(attempt_id)
            asset = self.assets.ingest(path, asset_id=asset_id, kind="video", metadata=metadata,
                provenance="synthetic_offline", producer_node_id=producer, producer_attempt_id=graph_attempt)
        self.journal.complete_asset(attempt_id, asset.revision_id)

    def download(self, attempt_id):
        with self.journal.guard():
            request = self.journal.request(attempt_id)
            try:
                row = self.journal._row(attempt_id)
                if row["provider_status"] != "completed":
                    raise AdapterError("INTERACTION_NOT_COMPLETE")
                if row["contract_hold"]:
                    raise AdapterError("CONTRACT_REVIEW_REQUIRED")
                existing = self._saved_result(attempt_id, request)
                if existing:
                    self.assets.path(existing, verify=True)
                    if not row["asset_revision_id"]:
                        self.journal.complete_asset(attempt_id, existing.revision_id)
                    return self.journal.public(attempt_id)
                result = self._results.get(attempt_id)
                locator = row["latest_locator"] or row["initial_locator"]
                if not result and not locator:
                    self._poll(attempt_id, request)
                    result = self._results.get(attempt_id)
                    row = self.journal._row(attempt_id)
                    locator = row["latest_locator"] or row["initial_locator"]
                if result and result.media_bytes:
                    self._save_media(attempt_id, request, result.media_bytes)
                    self._results.pop(attempt_id, None)
                elif locator:
                    # Original credentials are needed for a provider read, not
                    # to verify or preserve already-owned immutable bytes.
                    self._pins(request)
                    locator = file_uri(locator)
                    self._before_io(request, "file")
                    self.journal.read_intent(attempt_id, "file", self.clock(), self.policy)
                    response = self._call(request, "GET", locator)
                    if not self._http(attempt_id, response, operation="file"):
                        return self.journal.public(attempt_id)
                    info = normalize_file(response.body, locator=locator, policy=self.policy)
                    with self.journal.store.tx() as cx:
                        self.journal._event(cx, attempt_id, "file_state", info)
                    if info["state"] != "ACTIVE":
                        if info["state"] == "FAILED":
                            self.journal.problem(attempt_id, "FILE_PROCESSING_FAILED")
                        return self.journal.public(attempt_id)
                    self._before_io(request, "download")
                    self.journal.read_intent(attempt_id, "download", self.clock(), self.policy)
                    response = self._call(request, "GET", locator + ":download?alt=media", media=True)
                    if self._http(attempt_id, response, operation="download"):
                        self._save_media(attempt_id, request, response.body, expected_size=info["size_bytes"], expected_hash=info["sha256"])
                else:
                    raise AdapterError("MEDIA_RESULT_MISSING")
            except AuthorityUnavailable:
                raise
            except (ValueError, Conflict) as error:
                if getattr(error, "code", None) not in ("POLL_BACKOFF", "LOCAL_CANCELLED"):
                    self.journal.problem(attempt_id, getattr(error, "code", "MEDIA_VALIDATION_FAILED"))
            return self.journal.public(attempt_id)

    def _send_cancel(self, request, receipt):
        attempt_id = request.identity.attempt_id
        self._before_io(request, "cancel")
        response = self._call(request, "POST", INTERACTIONS + "/" + receipt + "/cancel", body={})
        if self._http(attempt_id, response, operation="cancel"):
            self._consume(attempt_id, request, response)

    def cancel(self, attempt_id):
        with self.journal.guard():
            request, row = self.journal.request(attempt_id), self.journal._row(attempt_id)
            with self.journal.store.tx() as cx:
                cx.execute("UPDATE v3_provider_attempts SET cancel_requested=1 WHERE attempt_id=?", (attempt_id,))
                if not row["dispatch_count"]:
                    cx.execute("UPDATE v3_provider_attempts SET phase='cancelled' WHERE attempt_id=?", (attempt_id,))
                self.journal._event(cx, attempt_id, "cancel_requested", {"financial_outcome": "unknown", "releases_reservation": False})
            if not row["receipt"] or row["cancel_count"] or row["provider_status"] in _TERMINAL:
                return self.journal.public(attempt_id)
            try:
                self._pins(request)
                with self.journal.store.tx() as cx:
                    cx.execute("UPDATE v3_provider_attempts SET cancel_count=1 WHERE attempt_id=?", (attempt_id,))
                self._send_cancel(request, row["receipt"])
            except AuthorityUnavailable:
                raise
            except (AdapterError, Conflict) as error:
                self.journal.problem(attempt_id, getattr(error, "code", "CANCELLATION_UNCERTAIN"))
            return self.journal.public(attempt_id)
