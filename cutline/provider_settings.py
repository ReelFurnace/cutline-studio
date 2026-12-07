"""Single-workspace, write-only Gemini settings and immutable run pins."""
import hashlib
import hmac
import json
import os
import re
import uuid

from cryptography.fernet import Fernet, InvalidToken

TEXT_CEILING = 10
VOICE_CEILING = 10
VIDEO_CENTS_PER_SECOND = 8  # Current Omni 720p price plus headroom, rounded up in USD cents.
VIDEO_MODEL = "gemini-omni-1.2-flash"
DEFAULT_MODELS = {
    "text": "gemini-3.8-flash",
    "narration": "gemini-3.8-flash-tts",
    "video": VIDEO_MODEL,
}
# Each choice must match a tested request format and its reserved ceiling above.
OPTIONS = {role: (model,) for role, model in DEFAULT_MODELS.items()}
_KEY = re.compile(r"[A-Za-z0-9._-]{20,512}")
_FINGERPRINT = "_legacy_key_sha256"


class ProviderSettingsError(ValueError):
    """A safe message describing unavailable or invalid provider settings."""


def install(cx):
    cx.execute("""CREATE TABLE IF NOT EXISTS cutline_provider_versions (
        id TEXT PRIMARY KEY, ciphertext TEXT NOT NULL, created INTEGER NOT NULL DEFAULT (unixepoch())
    )""")
    cx.execute("""CREATE TABLE IF NOT EXISTS cutline_provider_settings (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
        key_version TEXT REFERENCES cutline_provider_versions(id),
        models TEXT NOT NULL
    )""")


def _row(cx):
    return cx.execute("SELECT enabled,key_version,models FROM cutline_provider_settings "
                      "WHERE singleton=1").fetchone()


def _models(value):
    if (type(value) is not dict or value.keys() != OPTIONS.keys()
            or any(value[role] not in choices for role, choices in OPTIONS.items())):
        raise ProviderSettingsError("Choose supported Gemini models for scripting, narration and video.")
    return dict(value)


def _decode(value):
    try:
        values = json.loads(value)
    except (ValueError, TypeError):
        raise ProviderSettingsError("The saved Gemini model configuration is unavailable.") from None
    return values


def _vault():
    try:
        return Fernet(os.environ.get("CUTLINE_STORAGE_ENCRYPTION_KEY", "").encode("ascii"))
    except (ValueError, TypeError, UnicodeError):
        raise ProviderSettingsError("Gemini credential storage isn't configured on this server.") from None


def _secret(cx, version):
    row = cx.execute("SELECT ciphertext FROM cutline_provider_versions WHERE id=?", (version,)).fetchone()
    if row is None:
        raise ProviderSettingsError("The Gemini key pinned to this run is unavailable.")
    try:
        return _vault().decrypt(row[0].encode("ascii")).decode("ascii")
    except (InvalidToken, UnicodeError):
        raise ProviderSettingsError("This run's Gemini key couldn't be unlocked. Restore its original storage key.") from None


def _fingerprint(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def public_settings(cx, *, allow_legacy=True, include_key_mask=False):
    row = _row(cx)
    configured = bool(row["key_version"] if row else (allow_legacy and os.getenv("CUTLINE_GEMINI_KEY")))
    enabled = bool(row["enabled"]) if row else configured
    try:
        _vault()
        encryption_available = True
    except ProviderSettingsError:
        encryption_available = False
    ready = enabled and configured
    mask = None
    if row and row["key_version"] and (ready or include_key_mask):
        try:
            key = _secret(cx, row["key_version"])
            if include_key_mask and _KEY.fullmatch(key):
                mask = "****" + key[-4:]
        except ProviderSettingsError:
            ready = False
    return {**({"masked_key": mask} if include_key_mask else {}), "managed": row is not None, "enabled": enabled, "configured": configured,
            "ready": ready, "encryption_available": encryption_available,
            "source": "workspace" if row else ("legacy" if configured else "missing"),
            "models": _models(_decode(row["models"])) if row else dict(DEFAULT_MODELS),
            "options": {role: list(choices) for role, choices in OPTIONS.items()}}


def save_settings(cx, data):
    """Caller holds the workspace write transaction. Key is never returned."""
    enabled = data.get("enabled")
    if type(enabled) is not bool:
        raise ProviderSettingsError("Choose whether Gemini generation is enabled.")
    row = _row(cx)
    models = _models(data.get("models", _decode(row["models"]) if row else DEFAULT_MODELS))
    remove = data.get("remove", False)
    if type(remove) is not bool or (remove and ("key" in data or enabled)):
        raise ProviderSettingsError("Disable Gemini when removing the workspace API key.")
    version = row["key_version"] if row and not remove else None
    if "key" in data:
        key = data["key"]
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise ProviderSettingsError("Enter a valid Gemini API key or leave the key unchanged.")
        ciphertext = _vault().encrypt(key.encode("ascii")).decode("ascii")
        version = str(uuid.uuid4())
        cx.execute("INSERT INTO cutline_provider_versions(id,ciphertext) VALUES (?,?)", (version, ciphertext))
    if enabled:
        if not version:
            raise ProviderSettingsError("Save a Gemini API key before enabling generation.")
        _secret(cx, version)
    cx.execute("INSERT INTO cutline_provider_settings VALUES (1,?,?,?) ON CONFLICT(singleton) "
               "DO UPDATE SET enabled=excluded.enabled,key_version=excluded.key_version,models=excluded.models",
               (enabled, version, json.dumps(models)))
    return public_settings(cx)


def pin_for_run(cx, *, allow_legacy=True):
    """Return the credential/model pins while the run admission lock is held."""
    row = _row(cx)
    if row is not None:
        if not row["enabled"] or not row["key_version"]:
            raise ProviderSettingsError("Enable Gemini and save an API key in Settings before starting a live run.")
        _secret(cx, row["key_version"])
        return row["key_version"], json.dumps(_models(_decode(row["models"])))
    legacy_key = os.getenv("CUTLINE_GEMINI_KEY") if allow_legacy else None
    if not legacy_key:
        raise ProviderSettingsError("Save a Gemini API key in Settings before starting a live run.")
    return None, json.dumps({**DEFAULT_MODELS, _FINGERPRINT: _fingerprint(legacy_key)})


def load_for_run(cx, run, *, allow_legacy=True):
    """An admitted run can poll and collect only with the credential it pinned."""
    version, models_json = run.get("provider_key_version"), run.get("provider_models")
    if version:
        return _secret(cx, version), _models(_decode(models_json))
    if not allow_legacy:
        raise ProviderSettingsError("This run requires its own pinned workspace Gemini key.")
    # Unpinned historical runs cannot prove which key accepted their work.
    # Fingerprint-pinned runs can still use that exact key after Settings cutover.
    if not models_json and _row(cx) is not None:
        raise ProviderSettingsError("This older run has no saved Gemini key version. It was not retried with a different key.")
    key = os.getenv("CUTLINE_GEMINI_KEY")
    if not key:
        raise ProviderSettingsError("The legacy Gemini key for this run isn't available.")
    if not models_json:
        return key, dict(DEFAULT_MODELS)
    models = _decode(models_json)
    expected = models.pop(_FINGERPRINT, None) if isinstance(models, dict) else None
    if not isinstance(expected, str) or not hmac.compare_digest(expected, _fingerprint(key)):
        raise ProviderSettingsError("The Gemini key has changed since this run started. Resume requires the original key.")
    return key, _models(models)
