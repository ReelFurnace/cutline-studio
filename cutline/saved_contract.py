"""Wire identities for existing positional saved runs. This is a reader, not a migration."""
import json
import re

ACTION = "cutline.saved-action.v1"
QUOTE = "cutline.replacement-quote.v1"
ERROR = "cutline.saved-action-error.v1"
LEGACY = "cutline.execution.positional.v1"
UNSUPPORTED = "A compatible saved-run reader is required. Keep the original run and its saved outputs."


FIELDS = {
    "approve": set(), "video-captioned": set(),
    "resume": {"intent", "revision"},
    "replace": {"name", "kind", "ceiling", "confirmed", "quote_id", "quote_version"},
}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate fields are not supported.")
    return result


def _nonfinite(_):
    raise ValueError("Numeric values must be finite.")


def decode_action(raw):
    value = json.loads(raw, object_pairs_hook=_unique, parse_constant=_nonfinite)
    if not isinstance(value, dict):
        raise ValueError("A saved-run action object is required.")
    return value


def validate_versions(payload, action):
    """Old clients do not send these fields; present null is not absence."""
    has_action, has_quote = "action_version" in payload, "quote_version" in payload
    if ((has_action and payload["action_version"] != ACTION) or
            (has_quote and (action != "replace" or payload["quote_version"] != QUOTE)) or
            (action == "replace" and has_action != has_quote)):
        return {"error_version": ERROR, "code": "UNSUPPORTED_SAVED_ACTION_VERSION",
                "error": "This saved-run action needs a compatible client. Refresh this run before continuing."}
    if payload.keys() - FIELDS[action] - {"action_version"}:
        return {"error_version": ERROR, "code": "UNSUPPORTED_SAVED_ACTION_FIELDS",
                "error": "This action contains unknown fields. Refresh the saved run in a compatible client."}
    return None


def contract(raw, *, live):
    """Recognize original complete edits or the narrow historical poll-only receipt shape."""
    if raw is None:
        return "unplanned", []
    try:
        shots = json.loads(raw, object_pairs_hook=_unique, parse_constant=_nonfinite)
    except (TypeError, ValueError, RecursionError):
        return "unsupported", []
    if not isinstance(shots, list) or not 1 <= len(shots) <= 4:
        return "unsupported", []
    compact = {"beat", "model", "seconds", "ceiling"}
    common = {"beat", "text", "prompt", "frames", "seconds"}
    optional = {"pace", "model", "ceiling", "reference_mode", "reference_digests"}
    compact_only = all(type(shot) is dict and set(shot) == compact for shot in shots)
    for index, shot in enumerate(shots, 1):
        if not isinstance(shot, dict) or type(shot.get("beat")) is not int or shot["beat"] != index:
            return "unsupported", []
        keys = set(shot)
        if not compact_only and (not common <= keys or keys - common - optional or len(shots) != 4):
            return "unsupported", []
        if type(shot.get("seconds")) is not int or not 1 <= shot["seconds"] <= 15:
            return "unsupported", []
        if live and (not isinstance(shot.get("model"), str) or not shot["model"] or "ceiling" not in keys):
            return "unsupported", []
        if "ceiling" in keys and (type(shot["ceiling"]) is not int or shot["ceiling"] < 0):
            return "unsupported", []
        if not compact_only:
            if (type(shot["frames"]) is not int or not 1 <= shot["frames"] <= 450
                    or any(not isinstance(shot[k], str) or not shot[k].strip() for k in ("text", "prompt"))):
                return "unsupported", []
            if "pace" in shot and (type(shot["pace"]) not in (int,float) or not 0 < shot["pace"] <= 4):
                return "unsupported", []
            if "reference_mode" in shot and shot["reference_mode"] != "omni-reference-v1":
                return "unsupported", []
            if "reference_digests" in shot and (shot.get("reference_mode") != "omni-reference-v1" or
                    not isinstance(shot["reference_digests"],list) or len(shot["reference_digests"]) != 2 or
                    not all(isinstance(v,str) and re.fullmatch(r"[a-f0-9]{64}",v) for v in shot["reference_digests"])):
                return "unsupported", []
    if compact_only:
        return ("compact" if live else "unsupported"), shots
    return "positional", shots


def missing_paid_edit(cx, rid):
    return cx.execute("SELECT 1 FROM steps WHERE run_id=? AND provider IS NOT NULL AND name GLOB 'shot *' "
                      "AND state IN ('dispatching','accepted','uncertain','done','rejected') LIMIT 1", (rid,)).fetchone() is not None


def compact_receipt(cx, run, shots):
    """A compact edit is not a render plan; only its one known original operation can be read."""
    try:
        models = json.loads(run["provider_models"])
        rows = cx.execute("SELECT name,provider,request_id,ceiling FROM steps WHERE run_id=? AND state='accepted'",
                          (run["id"],)).fetchall()
        if (len(rows) != 1 or not isinstance(models, dict) or cx.execute(
                "SELECT 1 FROM steps WHERE run_id=? AND state IN ('uncertain','dispatching') LIMIT 1",
                (run["id"],)).fetchone()):
            return None
        row = rows[0]
        for shot in shots:
            if (row["name"] == f"shot {shot['beat']}" and row["provider"] == "gemini_omni"
                    and isinstance(row["request_id"],str) and row["request_id"]
                    and row["ceiling"] == shot["ceiling"] and models.get("video") == shot["model"]):
                return shot
    except (KeyError, TypeError, ValueError):
        pass
    return None
