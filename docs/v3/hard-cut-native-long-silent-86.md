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

## Hosted timeout follow-up

The first hosted positive attempt spent 133.839 seconds in the test callback
and hit the inherited 120-second short-profile ceiling inside the final mux,
before decoded timing verification. The total callback leaves at most 13.839
seconds for preceding fixture, measurement and normalization work. This is
consistent with a problem in the multi-input mux, not completed media or
proof that more time alone would fix it.

The private v2 command opens one sequential video stream using the [FFmpeg
concat demuxer](https://ffmpeg.org/ffmpeg-formats.html#concat). Its read-only
script is generated exclusively from ordered private encoder aliases, sealed
and rechecked before and after the native command; the command requires safe
relative names, file-only protocol and concat/MOV demuxers. Normalized files
remain app-encoded, sealed video-only inputs. The filter rebuilds the program
clock from frame order, then the existing full video/AAC decode and media
checks apply unchanged. No stream copy or implicit edit-length rounding.

The private mux's timeout is 20 seconds of launch/flush allowance plus
one second per 15 output frames (142 seconds at 1,830 frames), still clipped
to inherited per-process and operation limits and to the remaining shared
deadline. This is a finite local diagnostic guard, not a throughput guarantee
or a change to the legacy 120-second rule. The codec, paths, scratch,
decode, memory and file bounds do not change.
