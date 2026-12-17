# Synthetic interior visual intervals (#87)

This GitHub-hosted fixture characterizes a gap in the final export contract.
It does not add a Verify rule, execute an app export, or assert that any
defective export passes Verify. All files are local synthetic media, not
provider footage or creative approval.

The fixture independently encodes two distinguishable source clips and
joins their measured placements at frame 224. Each test variant retains
450 video frames on a 15,360 Hz clock, the same decoded zero-origin silent
AAC clock (720,000 program samples per channel plus the bounded encoder
tail), and the original four classified boundary marks. The companion
fixtures replace exactly the interior interval [80, 140) with either black
or repeated content from frame 79. The interior avoids the cut boundaries
and both sparse in-slot motion anchors. The full strict gray decode locates
the expected change at every frame without using the sparse anchor IDs as
evidence of motion. The unmodified moving source and matched authored dark
and still sources have different sealed hashes. In the authored controls
the change exists in the selected source before the final join, not just
in a free-text assertion. Use of small and intentionally high-contrast
fixtures limits the claims to these exact cases.

Clock and boundary results do not distinguish the contrived defects from
the authored controls. Continuous source-relative inspection of final
pixels is not implemented by these diagnostics. An appropriately scoped
private Verify feature must establish that separately before using it as
an acceptance condition. Do not generalize the fixture pixel thresholds
to shadows, intentional fades, letterbox, low movement, source cadence,
arbitrary footage or creative approval.
