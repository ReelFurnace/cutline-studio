"""Single-workspace, write-only Gemini settings and immutable run pins."""
from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class AccountKeySnapshot:
    """Private capability obtained only from the authenticated account's catalog root."""

    version: str
    ciphertext: str = field(repr=False)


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


    cx.execute("""CREATE TABLE IF NOT EXISTS cutline_account_provider_versions (
        id TEXT PRIMARY KEY, ciphertext TEXT NOT NULL, created INTEGER NOT NULL DEFAULT (unixepoch())
    )""")
    cx.execute("""CREATE TABLE IF NOT EXISTS cutline_account_provider_settings (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        key_version TEXT REFERENCES cutline_account_provider_versions(id)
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


def _decrypt(ciphertext):
    try:
        key = _vault().decrypt(ciphertext.encode("ascii")).decode("ascii")
        if not _KEY.fullmatch(key):
            raise ValueError()
        return key
    except (InvalidToken, UnicodeError, AttributeError, ValueError) as error:
        if isinstance(error, ProviderSettingsError):
            raise
        raise ProviderSettingsError("The saved Gemini key couldn't be unlocked. Restore its original storage key.") from None


def _secret(cx, version):
    row = cx.execute("SELECT ciphertext FROM cutline_provider_versions WHERE id=?", (version,)).fetchone()
    if row is None:
        raise ProviderSettingsError("The Gemini key pinned to this run is unavailable.")
    return _decrypt(row[0])


def _encryption_available():
    try:
        _vault()
        return True
    except ProviderSettingsError:
        return False


def account_key_snapshot(cx):
    row = cx.execute("""SELECT v.id,v.ciphertext FROM cutline_account_provider_settings s
        JOIN cutline_account_provider_versions v ON v.id=s.key_version WHERE s.singleton=1""").fetchone()
    return AccountKeySnapshot(*row) if row is not None else None


def account_public_settings(cx, *, include_key_mask=False):
    snapshot = account_key_snapshot(cx)
    ready, mask = False, None
    if snapshot is not None:
        try:
            key = _decrypt(snapshot.ciphertext)
            ready = True
            mask = "****" + key[-4:] if include_key_mask else None
        except ProviderSettingsError:
            pass
    return {**({"masked_key":mask} if include_key_mask else {}),
            "configured":snapshot is not None,"ready":ready,"encryption_available":_encryption_available()}


def preserve_original_account_key(cx):
    """Import the original private studio's configured server key once.

    Only call with the original account root after verifying public login and
    encrypted storage are configured. Never call this for a created tenant or
    overwrite an explicit workspace policy or account-key removal.
    """
    if _row(cx) is not None or cx.execute(
        "SELECT 1 FROM cutline_account_provider_settings WHERE singleton=1"
    ).fetchone() is not None:
        return False
    key = os.getenv("CUTLINE_GEMINI_KEY")
    if not key:
        return False
    save_account_key(cx, {"key": key})
    return True


def _validated_key(key):
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ProviderSettingsError("Enter a valid Gemini API key or leave the key unchanged.")
    return key.encode("ascii")


def save_account_key(cx, data):
    """Write the authenticated account's default; caller holds the catalog-root write transaction."""
    if not isinstance(data, dict) or not (set(data)=={"key"} or data=={"remove":True} and data["remove"] is True):
        raise ProviderSettingsError("Choose whether to save or remove the account Gemini key.")
    version = None
    if "key" in data:
        ciphertext = _vault().encrypt(_validated_key(data["key"])).decode("ascii")
        version = str(uuid.uuid4())
        cx.execute("INSERT INTO cutline_account_provider_versions(id,ciphertext) VALUES (?,?)", (version,ciphertext))
    cx.execute("""INSERT INTO cutline_account_provider_settings VALUES (1,?) ON CONFLICT(singleton)
                   DO UPDATE SET key_version=excluded.key_version""",(version,))
    return account_public_settings(cx)


def _effective(row, inherited_key, allow_legacy):
    if row is not None:
        if row["key_version"] or not row["enabled"]:
            return "workspace", row["key_version"]
        if inherited_key is not None:
            return "account", inherited_key
        return "missing", None
    if inherited_key is not None:
        return "account", inherited_key
    legacy = os.getenv("CUTLINE_GEMINI_KEY") if allow_legacy else None
    return ("legacy", legacy) if legacy else ("missing", None)


def _effective_secret(cx, source, value):
    if source=="workspace":
        return _secret(cx,value)
    if source=="account":
        return _decrypt(value.ciphertext)
    if source=="legacy":
        return value
    raise ProviderSettingsError("Save a Gemini API key in Settings before starting a live run.")


def _eligible(cx, inherited_key, allow_legacy):
    row = _row(cx)
    if row is not None and not row["enabled"]:
        raise ProviderSettingsError("Enable Gemini and save an API key in Settings before starting a live run.")
    source,value = _effective(row,inherited_key,allow_legacy)
    if value is None:
        raise ProviderSettingsError("Save a Gemini API key in Settings before starting a live run.")
    models = _models(_decode(row["models"])) if row else dict(DEFAULT_MODELS)
    return source,value,models


def resolve_for_request(cx, *, inherited_key=None, allow_legacy=True):
    """Use the current credential and models for an immediate, authorized request; no writes."""
    source,value,models = _eligible(cx,inherited_key,allow_legacy)
    return _effective_secret(cx,source,value),models


def resolve_suggestion_request(cx, *, inherited_key=None, allow_legacy=True):
    """Return the precise managed reference with the same credential snapshot."""
    source, value, models = _eligible(cx, inherited_key, allow_legacy)
    pin = value if source == "workspace" else value.version if source == "account" else None
    return _effective_secret(cx, source, value), models, pin

def _fingerprint(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def public_settings(cx, *, allow_legacy=True, include_key_mask=False, inherited_key=None):
    row = _row(cx)
    source,value = _effective(row,inherited_key,allow_legacy)
    configured = value is not None
    enabled = bool(row["enabled"]) if row else configured
    policy = ("disabled" if row and not row["enabled"] else
              "override" if row and row["key_version"] else "inherit")
    ready,mask = enabled and configured,None
    if configured and (ready or include_key_mask) and source!="legacy":
        try:
            key = _effective_secret(cx,source,value)
            if include_key_mask:
                mask = "****" + key[-4:]
        except ProviderSettingsError:
            ready = False
    return {**({"masked_key":mask} if include_key_mask else {}),
            "managed":row is not None,"enabled":enabled,"configured":configured,
            "ready":ready,"encryption_available":_encryption_available(),"source":source,"key_policy":policy,
            "models":_models(_decode(row["models"])) if row else dict(DEFAULT_MODELS),
            "options":{role:list(choices) for role,choices in OPTIONS.items()}}


def save_settings(cx, data, *, inherited_key=None):
    """Caller holds the workspace write transaction. Full keys are never returned."""
    enabled = data.get("enabled")
    if type(enabled) is not bool:
        raise ProviderSettingsError("Choose whether Gemini generation is enabled.")
    row = _row(cx)
    models = _models(data.get("models", _decode(row["models"]) if row else DEFAULT_MODELS))
    remove,inherit = data.get("remove",False),data.get("inherit",False)
    if (type(remove) is not bool or type(inherit) is not bool or
            (remove and ("key" in data or inherit or enabled)) or
            (inherit and ("key" in data or not enabled))):
        raise ProviderSettingsError("Choose whether to save, disable, or inherit the Gemini key.")
    version = row["key_version"] if row and not (remove or inherit) else None
    if "key" in data:
        ciphertext = _vault().encrypt(_validated_key(data["key"])).decode("ascii")
        version = str(uuid.uuid4())
        cx.execute("INSERT INTO cutline_provider_versions(id,ciphertext) VALUES (?,?)", (version,ciphertext))
    if enabled:
        if version:
            _secret(cx,version)
        elif not inherit and inherited_key is None and not (row and row["enabled"] and not row["key_version"]):
            raise ProviderSettingsError("Save a Gemini API key before enabling generation.")
    cx.execute("INSERT INTO cutline_provider_settings VALUES (1,?,?,?) ON CONFLICT(singleton) "
               "DO UPDATE SET enabled=excluded.enabled,key_version=excluded.key_version,models=excluded.models",
               (enabled,version,json.dumps(models)))
    return public_settings(cx,inherited_key=inherited_key)


def pin_for_run(cx, *, allow_legacy=True, inherited_key=None):
    """Verify and copy an inherited encrypted version inside the workspace admission transaction."""
    source,value,models = _eligible(cx,inherited_key,allow_legacy)
    key = _effective_secret(cx,source,value)
    if source=="workspace":
        return value,json.dumps(models)
    if source=="legacy":
        return None,json.dumps({**models,_FINGERPRINT:_fingerprint(key)})
    cx.execute("INSERT INTO cutline_provider_versions(id,ciphertext) VALUES (?,?) ON CONFLICT(id) DO NOTHING",
               (value.version,value.ciphertext))
    saved = cx.execute("SELECT ciphertext FROM cutline_provider_versions WHERE id=?",(value.version,)).fetchone()
    if saved is None or not hmac.compare_digest(saved[0],value.ciphertext):
        raise ProviderSettingsError("Unable to pin the account Gemini key for this run.")
    return value.version,json.dumps(models)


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

