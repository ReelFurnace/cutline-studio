# Minimum-duration runs

This is a feature-gated follow-up to the storyboard quality contract. The new Create field means **at least this many seconds**, not a target maximum. Enable the field/API admission only via `CUTLINE_ENABLE_MINIMUM_DURATION=1` after review. API clients send `minimum_duration_seconds` as a positive whole number. An omitted value and all existing runs retain their old contract and saved outputs.

A new run pins a versioned floor, beat count, spoken target and lower-bound exposure. Duration is part of submission identity; recovery still supports pending submissions that predate this field. The floor adds story beats instead of requiring a longer single provider clip, holding on a freeze frame, accelerating narration or truncating it to an editorial ceiling. [Gemini Omni](https://aistudio.google.com/docs/omni#control-video-duration) accepts whole 3–15 second text-to-video clips; the per-clip boundary and spending limits remain in force. Longer generated results still have to fit the run and account budgets.

Admission rejects an unaffordable minimum before paid work (that estimate is a lower bound, not a quote for the final output). After paid script and narration, the actual WAV timeline must meet the floor before any video is purchased. If short, the completed WAVs remain saved and the run shows the measured deficit; there is no automatic paid extension. Video costs are checked on the measured, rounded shot plan. Export still validates exact video frame count, stream duration and decodability. Captions remain beat-level.

## Operations

- The feature flag gates new admissions, not the safe continuation of a pinned run. Leave it off by default; do not enable during a mixed-version rollout.
- The database claim fence uses a version-aware claim counter: an older worker cannot move a new-plan run to processing. On an emergency downgrade after any versioned admission, keep paid work paused; an old supervisor may stop when it meets such a queued run. Never delete or change the pinned row to get around the fence. Confirm work is drained or return to a version-aware image.
- No provider capability or YouTube publishing scope is changed. Exporting a longer video does not establish eligibility for a third-party Shorts feed.
