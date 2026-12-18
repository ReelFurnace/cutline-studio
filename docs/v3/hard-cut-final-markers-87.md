# Private synthetic boundary-crop markers (#87)

This add-only pure classifier interprets fixed gray8 crops. It borrows the
first/last boundary arithmetic and BoundaryMarker rows from the #87 final
comparator, without supplying a CandidateSubject or concluding final acceptance.
The #91 atlas examines a full, fixed 720-frame lossless RGB sequence for
synthetic identity/props/geography. It neither assigns independently calibrated
source identities to a lossy hard-cut candidate nor interprets sparse cut PTS.
Reuse the fixture authorship/strict decode pattern, not the #91 classifier.

## Future trusted collector only

- Source calibrations come from the real retained synthetic source revisions
  (exact independently measured revision, hash, extent and scoped provenance)
  before and after strict decode, *not* a marker ID or ordinal supplied by the
  edit. Gather the source crop separately from the candidate and bind its exact
  byte hash. Each source uses one unique calibrated marker; repeated sources
  and byte-identical sources are out of profile. Verified source selections
  and the order of their placements come from the exact measured recipe.
- Author a stable 4×4 coded cell marker in a reserved gray region of
  synthetic footage. Each observed crop is exactly 16×16 contiguous gray8
  pixels, with each cell 4×4. The inner four pixels must all be at most 64
  or all at least 192. Six sentinel cells are 1,0,1,1,0,0 in row-major
  order; five one-hot cells encode one of five codes and five complement
  cells confirm it. Source and candidate must use the same calibrated crop
  geometry. No vanishing marker, mixed center or nearest-color match is
  scored as known. Numerical crop examples are not native robustness tests.
- In one owned attempt with exact closed candidate bytes, strictly decode and
  independently measure requested frame crops and their **real** frame PTS.
  Rehash the same candidate before and after all passes; obtain the crop
  stream's own hash before handing it to the classifier. Output only first
  and last observations of each slot (a one-frame slot once), in observed PTS
  order, never deriving a replacement PTS from the recipe or crop list length.
  Keep decoder and Python within the outer deadline/disk/output caps; this
  slice executes no command and cannot establish same-file custody.
- A decoded marker known from independent source calibration is mapped to the
  source's slot, not the expected slot at that PTS. If a complete known set
  matches the exact candidate scope, a future caller can construct a
  NativeMarkerProof for the final comparator. If the known set is complete
  but a marker is wrong, forward the observed wrong ordinal so #252 can fail
  it. If some marks are missing or unknown, don't fabricate a complete
  proof; keep known mismatches available as a separate diagnostic and leave
  final acceptance held.

No real-video identity, temporal coverage beyond tested anchors, waveform,
VTT, receipt, publishing, or creative approval is asserted.
