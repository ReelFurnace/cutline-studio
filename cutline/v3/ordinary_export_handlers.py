"""Additional Verify evidence for the current private ordinary local worker.

Archived integrations continue to import cutline.v3.render's frozen handlers.
This module supplies no alternate render authority or provider path.
"""
from dataclasses import replace

from .audio import mix_audio
from .execution import COMPILER_VERSION
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, canonical
from .ordinary_export_evidence import verify_mixed_signal, verify_placed_visuals
from .render import _sources, _write, validate_export
from .timeline import read_timeline, webvtt


def with_ordinary_export_checks(handlers, *, limits=DEFAULT_LIMITS):
    """Keep legacy, pinned-caption, and special native handlers unchanged."""
    previous = handlers["verify"]

    def verify(context, destination):
        if context.revision.compiler_version != COMPILER_VERSION or context.revision.mode != "offline":
            return previous(context, destination)

        timeline_asset = context.inputs["_timeline"]
        data = read_timeline(context.assets.path(timeline_asset, verify=True))
        if "pinned_caption_evidence" in timeline_asset.metadata:
            raise MediaError("CAPTION_EVIDENCE_CHANGED", "This execution did not authorize the saved caption method.")
        tools = ToolRunner(limits=limits, cancelled=context.cancelled)
        paths = _sources(data, context.inputs, context.assets, runner=tools, limits=limits)
        caption_asset = context.inputs["_captions"]
        caption_path = context.assets.path(caption_asset, verify=True)
        if caption_path.read_bytes() != webvtt(data).encode("utf-8"):
            raise MediaError("CAPTION_REVISION", "The caption artifact does not match the pinned timeline.")

        def expected_mix(decoded, _audio):
            # The existing read-only decoder owns temporary PCM lifetime and
            # admission. Rebuild the independently expected legacy mix from
            # the same authentic sources, not the Render result.
            remaining = limits.max_temporary_bytes - decoded.stat().st_size
            scoped = replace(limits, max_temporary_bytes=max(0, remaining))
            expected = decoded.parent / "expected-mix.wav"
            mix_audio(data, context.inputs, context.assets, expected, runner=tools, limits=scoped)
            return verify_mixed_signal(expected, decoded, data, runner=tools)

        narrated = data["audio_policy"] == "external_narration"
        rendered = context.inputs["_render"]
        path = context.assets.path(rendered, verify=True)
        report = validate_export(path, data, runner=tools, limits=limits,
                                 verify_decoded_audio=expected_mix if narrated else None)
        if report["artifact_sha256"] != rendered.sha256:
            raise MediaError("EXPORT_REVISION_CHANGED", "The saved video changed during verification.")
        if narrated:
            # The legacy validator calls this its pinned-audio hook. Keep the
            # ordinary bounded detector distinct from pinned caption timing.
            report["ordinary_mix_signal"] = report.pop("pinned_audio_timing")
        report["source_relative_visual"] = verify_placed_visuals(path, data, paths, runner=tools)
        for logical in data["source_revisions"]:
            context.assets.path(context.inputs[logical], verify=True)
        context.assets.path(rendered, verify=True)
        context.assets.path(caption_asset, verify=True)
        if tools.cancelled():
            raise MediaError("MEDIA_CANCELLED", "Export verification was cancelled before completion.")
        _write(destination, canonical(report).encode())
        return {key: report[key] for key in ("schema_version", "technical_status", "creative_status")}

    return {**handlers, "verify": verify}
