# Verify the visual duration floor (#84)

Run against a completed, stable local synthetic MP4, not an in-flight export:

    python tools/v3_export_floor.py export.mp4 --minimum-seconds 61

An exit of 0 means a continuous 30 fps visual track starting at time zero contains at least the requested number of decoded frames. Decimal seconds round **up** to the next frame when necessary. A 1,830-frame edit passes a 45s or 61s floor but fails 61.000000001s by one frame. Audio duration, container duration alone and requested provider clip lengths are not proxies for decoded visual coverage. The checker does not add frames, speed up narration or modify the export.

Code 2 with `below_floor` reports the missing frame count. Code 2 with `not_verified` means no accepted measurement was obtained: see the diagnostic (resource budget, unsupported stream layout, missing tools, nonzero start, etc.). This offline profile reuses the bounded H.264 decoder and accepts only 30 fps. The default 7,200-frame decode budget, limits on bytes, pixels, tool output and execution time remain enforced; an insufficient verifier budget is not a product duration limit.

This is a release-evidence tool, **not** the floor-only admission feature. It neither proves moving imagery or subjective quality nor checks narration alignment, spending, or runtime compatibility. No user request, persisted revision, worker or provider can select this verifier as a rendering profile. Historical data and source-pinned readers are unchanged. Do not close #84 or advertise >60s support on the strength of this check. New-run intent, protected full-plan admission, versioned timeline and render/replay support must be integrated and tested first.

Regression: `python -m unittest discover -s tests -p test_v3_export_floor.py -v`.
