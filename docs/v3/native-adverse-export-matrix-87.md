# #87 native adverse offline matrix

`tests/test_v3_export_native_adverse.py` builds bounded synthetic artifacts on
the GitHub-hosted FFmpeg/ffprobe toolchain. It uses the existing native
verifiers, real decodes/checksums, real measured timeline/recipe, and a real
V3 Worker negative. No production routing, provider, billing or publication
authority is used. A scoped technical pass is not creative acceptance.

| Fixture | Expected evidence |
|---|---|
| Complete portrait H.264/AAC, moving after an intentional 5-second still prefix | Existing offline verifier passes sampled variation and exact output hash; strict private stream/clock checks confirm 450 frames, endpoint 230400 ticks, and bounded zero AAC. Creative result remains not reviewed. |
| Complete landscape H.264/AAC | Actual orientation rejected independently by existing offline and strict native checks. Real V3 Verify holds a deliberately retained bad Render and public artifact API offers no export. |
| No AAC stream | Both checks refuse the actual missing stream. |
| Exact-clock source remuxed shorter | Actual short frame count checked and rejected. |
| Captured MP4 with variable presentation timestamps | Native FFprobe proves a physical 1024-tick gap alongside ordinary 512-tick deltas; actual VFR/non-contiguous clock rejected. |
| Truncated real `mdat` with original `ftyp` and complete fast-start `moov` | No technical pass; host may report strict decoder failure, count or clock failure according to what it can still observe. |
| Silent actual AAC against compiled genuine retained Flite narration | Offline validator reports missing narration, not a synthetic content guess. |
| Actual saturated source WAV | Clipped source PCM rejected at timeline intake. It is **not** AAC clipping coverage. |
| Caption cue exceeds compiled output | Timeline verifier rejects before an export is validated; this is not a mutated raw sidecar round-trip. |
| Entire actual black or frozen output with otherwise readable layout | Existing motion sampler rejects zero variation. This does not prove interval-by-interval freeze/black detection. |

The strict byte/clock analyzer receives an actual measured recipe but does not
mint a claimed export receipt. A refusal or unavailable decoder is not a pass.
The negative app run demonstrates publication denial separately; other
fixtures are never submitted for publication. Existing invariants are not
weakened.

Still separate: #273's actual silent/narrated receipt, current producer/caption
bytes and restart/cancel tests; decoded AAC clipping and wrong-but-nonzero
narration in a real finalized render; sustained or inserted black/frozen
interval detection with duration/intent awareness; corrupted raw VTT/endpoints
through the same claimed Verify path; WSGI/browser reason, revision display and
edit/reapproval; viewer/creative verdict. No claim on production or arbitrary
input profiles.
