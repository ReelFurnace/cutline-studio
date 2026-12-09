# Measured offline media execution

This increment produces actual local moving video, synthesized speech, an
independent timeline, WebVTT captions and a decoded MP4 through the durable V3
worker. It is a software execution demonstration. Synthetic test patterns and a
local Flite voice do not establish AI generation quality, identity continuity,
provider entitlement, production readiness or factual accuracy.

The implementation is isolated in `cutline/v3/audio.py`, `timeline.py`,
`render.py` and `media_probe.py`. It does not call legacy media editing, live
providers, remote URLs or credential lookup. The service-owned capability
registry is the authority for admitted work; clients cannot replace it with
fixture prices or model-authored measurements.

## Working vertical slice

`offline_handlers()` supplies the six named handler kinds expected by the V3
worker: `video`, `audio`, `timeline`, `render`, `captions` and `verify`. Each
handler writes to its private attempt destination and returns measured metadata.
The worker registers a fresh immutable asset revision and commits the matching
claim. Explicit silence is represented by the worker's local silence node and
never calls the speech handler.

The motion handler renders a moving FFmpeg calibration pattern with native
24 fps H.264 video and an audible AAC tone. The tone deliberately tests muting.
Shot text is retained as creative intent; it is not inserted into an FFmpeg
filter, interpreted as code, or claimed to have been realized by a video model.
Conditioning and reference modes are explicitly unsupported by this adapter.

The command below creates a new evidence directory and uses the actual
execution compiler, store, immutable assets, worker and media handlers:

```sh
python tools/v3_render_fixture.py --shots 7 --output /tmp/cutline-v3-seven
python tools/v3_render_fixture.py --shots 2 --silent --output /tmp/cutline-v3-two
python -m unittest discover -s tests -p test_v3_media.py -v
```

The CLI uses `registry.offline_profiles()`. Its canonical fixtures share a
24-second final duration and obey the registry's 3–15-second source envelope:

| Shot count | Placement lengths in output frames | Final frames |
| --- | --- | --- |
| 2 | 270, 450 | 720 |
| 4 | 90, 90, 150, 390 | 720 |
| 7 | 90, 90, 90, 90, 90, 120, 150 | 720 |

These are test cases, not creative targets. The two-shot fixture has no minimum
duration. Other fixtures use an explicit 450-frame minimum. Preferred target
and hard minimum/maximum remain separate: a 720-frame edit can be valid with a
900-frame preferred target when its minimum and maximum permit that length.

Narrated fixture planning first measures a local synthetic take to choose an
honest draft speech window. The real audio worker then produces and persists
its pinned take. No paid synthesis is used at either step. The harness traverses
the service/compiler/store/worker boundary; authenticated HTTP admission and
playback are separately exercised by the API integration suite.

## Timing and source authority

`compile_timeline(manifest, *, assets, asset_store, runner=None, limits=...)`
returns an immutable `CompiledTimeline` with a digest and defensive `to_dict()`.
It recompiles only the rendering boundary of a draft already accepted by the
execution compiler. It also checks duration bounds, track coverage, source
references, supported audio intent and resource counts before rendering.

Every used asset is resolved through `AssetStore.path(..., verify=True)` and
probed from its bytes. The measured core fields must match the immutable asset
record. A missing source, changed hash, substituted revision, forged measurement
or malformed timeline causes a hold. A filename, extension or client-supplied
`measured_duration_frames` never proves coverage.

The timeline uses integer frames at 30 fps. Video `source_in_frame` is measured
in this normalized output clock, relative to the first decoded source frame.
Native frame rate and duration remain rational measurements in source metadata.
The compiler compares source seconds with requested trim seconds using exact
fractions. Native 24 fps is normalized to 30 fps while preserving seconds; source
frame numbers are not mistaken for output-frame numbers.

Placements cover their full visual and audio tracks in order. Gaps, overlaps,
negative offsets and unsupported transitions are rejected. Only explicit hard
cuts are implemented. At most 24 visual placements and 32 audio placements are
accepted. These are upper bounds, not reasons to add shots. Source replacement
changes the timeline's revision binding and digest; it cannot silently reuse
the old render evidence.

## Speech, silence and caption precision

The pinned fixture voice is `offline-flite-slt`. Its request text is split at
conservative sentence boundaries, preserving common abbreviations, decimals,
quotation punctuation and repeated words. Visual cuts play no role in this
split. Each utterance is synthesized locally and decoded as native mono 16 kHz
PCM. Joining utterances adds an explicit 200 ms local pause. The primary speech
artifact retains this PCM; stereo/sample-rate conversion and peak attenuation
occur only in the mix derivative.

The synthesized utterance windows are measured in native samples. Their
metadata includes the transcript digest, voice, alignment implementation and
sample offsets. They are **utterance windows**, including any silence produced
inside a take. They are not forced-aligned first/last-word timestamps, and no
word confidence score is invented. External/imported speech without supported
alignment produces an inconclusive caption result.

The full measured speech must fit its planned window. The only automatic timing
adjustment is at most one output frame of explicitly recorded sample rounding.
Longer or substantially shorter speech causes `SPEECH_TIMING_HOLD`. Nonzero
speech source trims require reviewed alignment and are held. There is no time
stretching, automatic repurchase or long unexplained silent tail inserted to
make a plan appear feasible.

Caption cues inherit absolute offsets from audio placements, so they can cross
any visual cut. Measured utterances are wrapped at 42 characters with at most
two lines and a 500 ms minimum window. An utterance that cannot meet those
constraints is marked inconclusive instead of assigning invented internal word
timings. Caption timestamps use millisecond rounding with a 1 ms endpoint
tolerance. They cannot outlive their measured narration window. Unicode is
preserved and WebVTT markup is escaped. Captions are delivered as a separate
WebVTT revision; this increment does not claim burned-in captions or word-level
alignment.

The audio policy is explicit:

| Policy | Behavior |
| --- | --- |
| External narration | Mix measured PCM placements; mute every source clip's native audio. |
| Fully silent | Generate local zero-valued PCM samples; mute every native source; issue no speech request. |
| Ambience, music or native dialogue | Unsupported until admitted source/rights evidence and a tested track contract exist. |

No narration is therefore not interpreted as permission to retain native
speech or music. Every silent interval remains explicit. The output mix is
48 kHz stereo PCM, with 1,600 samples per output frame, then encoded as one AAC
track. Source peak clipping and silent narration are rejected. Peaks may be
attenuated to a conservative ceiling; this is not a loudness or intelligibility
certification. Listening review, LUFS normalization, licensed optional audio,
ducking and native-dialogue support remain downstream work.

## Rendering and export evidence

The renderer first checks the installed FFmpeg filters and codecs. Each source
is decoded, its timestamps reset, normalized to 30 fps, trimmed by explicit
frame bounds, resized while preserving aspect ratio, padded spatially if
necessary, and encoded as a temporary H.264 segment. Spatial borders are not
temporal padding. There is no `tpad`, still-image loop, repeated terminal-frame
extension or speed change. Ordinary frame-rate resampling can repeat samples
when converting 24 fps to 30 fps; it does not extend source time.

Only server-generated segment names enter the concat list. The final mux uses
the concatenated video and independently mixed audio. Video source sound is
never mapped into the export. Before completion, the renderer checks the actual
frame count, output profile, complete video/audio decode and audio sample
coverage. It then publishes to a new destination with an atomic no-clobber hard
link and directory fsync. Existing exports are not overwritten. The worker
subsequently ingests a new immutable revision; a cancelled or failed run does
not advertise a partial temporary MP4.

The verification node rechecks pinned sources, regenerates the expected caption
bytes, checks the saved caption revision and fully validates the saved export.
The evidence includes artifact and source hashes, source revisions, timeline
digest, render version, dimensions, rate, frame count, audio statistics and
caption precision. Render metadata also records the actual tool version,
resource limits and elapsed time.

The output profile is H.264 in MP4, 720×1280, constant 30 fps, with one 48 kHz
stereo AAC soundtrack. Video frame-count tolerance is zero. AAC decoding may
expose at most 1,024 trailing codec samples beyond the exact timeline sample
count. This codec tail is not accepted as extra story or speech time.

Frame variation is sampled at 5 fps on a reduced grayscale image. A completely
frozen export fails. Variation is limited technical evidence: it does not prove
that every clip moves, that a deliberate quiet moment is wrong, that a face is
consistent, or that the edit is good. Full-clip freeze/black detection,
intent-aware multimodal review and human creative approval remain separate
gates. Successful durable execution finishes in `review`, not production
approval.

## Process and ingestion limits

The supported runtime is Linux with FFmpeg, FFprobe and `prlimit`. The tested
binary reports FFmpeg `7.1.5-0+deb13u1`. Deployment must install the required
codecs/filters, including Flite for synthetic speech tests. Availability is
checked against the installed binary rather than assumed from documentation.

| Bound | Default |
| --- | --- |
| Probed media file | 128 MiB |
| Child output file | 256 MiB, reduced to remaining temporary allowance |
| Render intermediates and reserved verification scratch | 512 MiB |
| Captured stdout plus stderr per child | 1 MiB |
| Child virtual address space | 2 GiB |
| Source duration | 60 seconds |
| Source dimensions | At most 4096 on either axis and 8,388,608 pixels |
| Source frame rate / decoded frames | At most 120 fps / 7,200 frames |
| Individual child wall time | At most 180 seconds; smaller workload-derived budgets apply |
| One handler's tool-runner lifetime | At most 300 seconds |
| Encoder/decoder threads | Two; filter threads are constrained separately |
| Disk headroom | 64 MiB plus a workload allowance before rendering |
| Timeline JSON / creative graph | 256 KiB / existing V3 manifest limits |

Child processes run with argument arrays, no shell, closed stdin, a fresh process
group and an environment that excludes inherited credentials. `prlimit` applies
address-space, file-size, CPU and descriptor limits before exec, without a
thread-unsafe Python `preexec_fn`. Pipe readers stop on their byte ceiling and
terminate the process group on timeout or cancellation. Diagnostics expose safe
codes and constant explanations rather than raw tool stderr or private paths.

Only verified local regular files are accepted. Paths containing traversal or
symlinks are rejected; HTTP inputs use opaque workspace-scoped asset revisions,
not paths. MP4 signatures, H.264/AAC streams and bounded decoded timing are
checked. WAV input is bounded mono/stereo 16-bit PCM at supported sample rates.
Variable-frame-rate inputs and discontinuous timestamps are explicit holds in
this profile. Remote imports, HLS, arbitrary playlists, archives and external
MOV data references are unsupported. Protocol and demuxer allowlists constrain
FFmpeg inputs; prompts and caption text never enter filter expressions.

These are execution controls, not a claim that FFmpeg is a security sandbox or
that a dependency vulnerability audit has passed. Container isolation, deployed
binary provenance, reachable vulnerability review and capacity qualification
remain release work under #102/#105.

## Evidence and remaining issue scope

The real-media suite uses the actual compiler/store/worker path and local files.
It covers 2/4/7-shot exports, 24→30 fps, independent speech and silence, mixed
audio rates/channels, deterministic timeline digests, source reuse after restart,
malformed or short media, forged records, missing audio, frozen exports, caption
boundaries, unsafe-looking filenames, unsupported conditioning, variable timing,
dimension/byte bounds, disk exhaustion, child timeout/cancellation and bounded
diagnostics. No paid/network provider request is part of the suite.

This is partial implementation evidence for #81–#84, #86/#87, #101/#102 and
#105. Provider speech/polling contracts, word-level alignment, meaningful AI
footage, complete media QA, authenticated release evidence and production
qualification remain open. The receipt and durable execution semantics of #85
are owned by the execution increment, not inferred from a successful render.

Primary implementation references:

- [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html): timestamp reset, fps, trim, resampling and concat behavior.
- [FFmpeg protocols](https://ffmpeg.org/ffmpeg-protocols.html): protocol allowlists.
- [FFprobe](https://ffmpeg.org/ffprobe.html): bounded machine-readable stream and decoded-frame observations.

The actual local test results are the compatibility evidence for this binary;
the documentation alone does not establish a deployment's codec support.
