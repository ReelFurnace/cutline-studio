# ReelFurnace Studio

A clean-slate, private studio for making full-motion vertical shorts. Independent
code, storage, database and runtime; not a migration of an existing application.

ReelFurnace is the product name. Existing deployments keep their hostname,
Compose project, database volume, and `CUTLINE_*` configuration keys so the
rebrand does not interrupt access or disconnect saved runs.

## Run it

Python 3.12+, dependencies from `requirements.txt`, FFmpeg with H.264 and the flite filter, and FFprobe:

```sh
python -m pip install -r requirements.txt
python -m cutline.server
```

Open http://127.0.0.1:8078/create, choose **Offline demo**, and enter any brief.
This mode ignores the brief and voice selection: it uses a built-in science
script, local narration, and animated test patterns. It produces an actual
reviewable MP4 without provider traffic. It is not a substitute for live AI
video. Use a disposable data folder with `--data` for tests.

For a private hosted deployment set a separate, randomly generated
`CUTLINE_OWNER_PASSWORD` (24 characters or more), then run
`docker compose up -d --build`. The default host binding is loopback port 8078.
Place it behind a TLS reverse proxy with its **own hostname**, keep the container
port private, and sign in with username `owner`. Do not send the password or
provider keys in chat, source code, commands logged by CI, or URLs. Caddy or
another reverse proxy should restrict request size, apply connection limits and
enforce HTTPS. Until HTTPS is set up, don't make the service internet-facing.
Use a named volume and back up the SQLite database and artifacts together while
the studio is stopped, to a separate private location. Check disk capacity and
test restoring a copy before accepting regular traffic.

## Live generation

Provision **new, separately scoped** server-side Gemini credentials as
`CUTLINE_GEMINI_KEY` and opt in with
`CUTLINE_ENABLE_LIVE=1`. The UI confirms the run's authorization before starting.
No provider calls are made by CI, startup, or the demo mode.

`Brief → Script → Narrated beats → Pinned frame timeline → Motion shots →
FFmpeg export → Checks → Owner review`

- The initial format is an English explain-the-idea Short, four beats and an
  elastic 24–36 second runtime. One selected voice is used across all beats.
  Gemini is given different delivery direction for the hook, setup, reveal,
  and payoff, while keeping the selected voice. Captions follow whole beats;
  they are not word-aligned. Preview captions are optional. The original MP4,
  standalone WebVTT, and an opt-in captioned MP4 are separate downloads.
  Preparing the captioned copy only uses local FFmpeg; it never reruns generation.
- Full-motion clips use Gemini Omni 1.2 Flash at 720p, not stills. A shot is purchased only after all
  narration is measured and the whole edit fits. Shorter or longer narration
  within the window changes the cut, not the narrator.
- SQLite WAL tracks the immutable edit, provider attempts, receipts, budget
  reservations, and events. Each completed artifact is stored independently.
  A restart resumes only the missing work. A known pending request can be polled
  again. Unknown submissions are held for reconciliation rather than buying
  another clip. Provider rejection and an unusable response are reported separately;
  neither proves the provider did not bill. When the provider confirms a terminal failed shot, the owner
  can authorize a replacement while retaining the original charge estimate. A
  confirmed unusable narration can also be replaced once without regenerating
  the saved script or any completed beats.
- Authorized estimated exposure is enforced transactionally. It is not the
  provider invoice. Ceiling assumptions: $0.10 for Gemini script and each
  Gemini TTS call, and $0.08 reserved per requested second of Gemini Omni 1.2 Flash at
  720p. Check pricing before live rollout. Invalid timing or input can still
  result in charges for the script and narration generated before that check.
- Only one worker may open a studio data volume. This is a single-owner,
  single-host beta, with an authenticated review studio and downloads, not a
  multi-user production service. Publishing is a local dry-run rehearsal; there is no live upload or legacy account migration.

## Verify

```sh
node --check web/studio.js
node --check web/home.js
python tests/run-create-recovery.py
python -m unittest discover -s tests -v
```

Offline tests cover deduplicated admission, spending limits, interrupted provider
requests, receipt reuse, no purchase on invalid timing, real FFmpeg export,
review authorization and HTTP byte ranges. A controlled live canary is a
separate acceptance gate for actual provider responses, speech quality, and billing.

Provider docs: [Gemini speech](https://ai.google.dev/gemini-api/docs/speech-generation),
[Gemini Omni video generation](https://ai.google.dev/gemini-api/docs/omni),
[Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing).

For the private release checklist and multi-worker roadmap, see
[Launch and operations](docs/launch.md).

Existing unfinished runs with receipts from the retired motion provider are kept
read-only for reconciliation. No migration resubmits those shots or erases costs.

Live timing targets 24–36 seconds. When needed, a bounded local tempo pass
can fit narration into a 22–40 second edit, preserving the original audio.
The measured revised timings drive shot lengths, captions and pre-purchase costs.


For workspace defaults, Google sign-in, and the read-only YouTube connection and publishing rehearsal, see [Settings and Google setup](docs/google-and-settings.md).

### On-demand topic suggestions

Set `CUTLINE_ENABLE_TOPIC_SUGGESTIONS=1` to enable **Suggest a topic** on Create. Set
`CUTLINE_TRENDS_REGION` to the Google Trends country code (default `IN`).
Save a channel brief and enable a workspace Gemini key. Only the owner's default
workspace can use its configured legacy key. Public members can use suggestions
only after onboarding and when public live mode is enabled, using their own key. Gemini drafts
from the regional [Google Trends Trending Now feed](https://support.google.com/trends/answer/3076011),
workspace preferences, and recent Short briefs. Saved and in-progress live topics
are screened before returning a suggestion. Reworded near matches are filtered,
but novelty and factual claims still need editorial review.

A click can incur one Gemini text charge. It cannot create a video run or use a
Short's budget. Requests are opt-in, limited to one per minute per workspace,
three per workspace per UTC day, and six studio-wide per UTC day; errors count
toward the attempt limit and are never automatically retried. No relevant,
distinct trend means no fabricated suggestion. Existing typed text isn't replaced
unless you choose to use the draft.
