# Private minimum-only 61-second native hard-cut profile (#84/#86)

A separate offline diagnostic profile reuses measured source pins, the native
normalization spool and bounded hard-cut mux. It admits 1,801–1,830 frames at
30 fps only for an explicitly full-silence edit, with a declared minimum and
no target, maximum, narration, captions or overlap. All existing per-source,
byte, process, temporary storage and dimension limits still apply. A tighter
caller duration limit or frame budget is not widened. The default/legacy
recipe, runtime admission and serialization are unchanged.

The synthetic diagnostic writes the exact whole zero PCM window locally,
muxes AAC with 720×1280 H.264 and strictly decodes the private result against
the precise presented count, exclusive endpoint and silence envelope. It does
not provide a render receipt, file path, worker installation, publication or
proof of provider quality. It does not widen the existing native audio,
marker and sidecar observers.

The hosted witness covers a 1,801-frame minimum yielding 1,830 real frames
(61 seconds), five unequal shots with mixed source sizes and clocks, and
matching decoded silent AAC. The hosted test checks two separately measured,
different frames inside each slot. This sparse check establishes visible
change at those samples, not continuous-motion or creative acceptance for
arbitrary media. A 1,831-frame request, a tighter frame/duration/disk envelope
and a non-minimum-only request are rejected before normalization.
