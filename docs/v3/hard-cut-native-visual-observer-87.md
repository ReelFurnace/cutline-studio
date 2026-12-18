# Private native hard-cut marker observations (#87)

The existing hard-cut rehearsal and private AAC-clock rehearsal remain
unchanged. A separate private sibling now observes real synthetic visual marks
before its owning temporary directory closes, with no path or caller hook.

The first supported fixture has 2–5 distinct retained synthetic 720×1280,
30 fps sources, placed from frame zero. A coded 16×16 marker is authored at
the exact center (352,632). Originals are independently calibrated from
their actual frame zero in the same private snapshot, not from edit order
or normalized output. Each original must rehash to its admitted revision
and digest before/after observations and around the final candidate.
Repeated sources, nonzero trims, or nonmatching geometry/rate are held
rather than applying an approximate transform.

The collector asks FFmpeg to decode only requested anchor crops. A fixed
split filter emits tiny gray8 crops and SHA-256 framehash records in the same
command. It requires actual stream time base 1/15360 and each reported packet
PTS and SHA-256 to match its exact retained crop. It does not construct a
timestamp from raw crop count. One exclusive ephemeral framehash file with a
4 KiB cap remains below the existing control reservation; native and Python
work stay in the owned context with the same deadline and disk reserve.
Candidate size and hash are observed before and after. No claim is made
against a privileged writer inside private scratch.

The #257 classifier consumes the exact observations and distinguishes
missing/ambiguous marks from known wrong marks. The hosted fixture defines
an actual clean 15-second hard cut and a deliberate known code just before
the cut followed by an unavailable marker at the far end. Framehash grammar,
PTS and digest cross-checks also have numeric controls. Runtime success still
requires hosted evidence; this does not observe generic unmarked video or
attest final export, waveform, VTT, receipt authority or publication.
