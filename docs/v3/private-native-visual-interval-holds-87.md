# Opt-in private source-relative visual interval witness (#87)

A trusted offline caller may explicitly choose
`private_claimed_export_handlers(visual_intervals=True)` or the matching
narrated registry. This is not a route, user setting, compiler upgrade,
ordinary worker option or permission to publish. Without the opt-in there
are no extra decodes or changes to recipe identities, media bytes, receipts
or historical reads. Old private receipts without the versioned
`visual_intervals` subsection retain their exact meaning and reopen behavior.

After the existing native validator proves the entire exact video and AAC
clocks, the scan compares every decoded ordinal of the final retained MP4
with the corresponding already-normalized, trimmed, hashed source slot.
The private worker checks retained candidate/source bytes and cancellation
around each capture. In the silent path, the exclusive Worker lock holds
throughout and the exact active Render claim is checked at entry and again
at the final receipt write. The narrated path additionally re-reads its
bound active claim during custody checks before copying or staging. The
scan never reopens a raw selected source pathname, synthesizes frames,
uses speech as a motion signal, crosses placement boundaries, or persists
diagnostic pixels.

The first opt-in is intentionally limited to exactly two slots and at most
720 frames. Three bounded native reads at 24×24 grayscale share the existing
deadline and cancellation, not a new resource grant. Maximum per-candidate
trace is 414,720 bytes. Unsupported profile, insufficient shared limits, or
ambiguous motion/source agreement are recorded as `inconclusive`. A clear
hold requires a long contiguous interior black or held-frame run, large
contemporaneous differences and meaningful changes in the normalized
source, and agreement before and after within the same slot. Merely dark,
low-motion, or intentionally still source footage is not a hold. A matched
source control can pass the existing technical checks; the new summary
`no_clear_contradiction` is never creative, semantic or general visual
quality acceptance.

Hosted tests run the real private Worker/Render/Verify with a moving
baseline, intentionally authored dark/still source controls, and isolated
final-mux black/held-image injections preserving planned stream clocks.
Only the two clear contradictions may hold, before any completed Render,
Verify, durable success or public export. This is not deblurring, a
general shot/fade or pixel-perfect fidelity detector, a claim about
arbitrary clip counts/lengths or provider footage, or proof that older
exports were rechecked.

The opt-in belongs to the trusted registry that performs Render; it is
not an immutable compiler/revision field or a Verify prerequisite. A
default Render followed by an opted-in Verify cannot acquire a summary,
and an opted-in Render followed by a default Verify retains any valid
summary already bound to the original Render receipt. Hosted restart
controls exercise both directions using the same saved candidate, without
re-rendering or reinterpreting historical receipts.
