# #81: Pinned narration fixture, offline only

The test harness opts in through the trusted local Python entry point
`cutline.v3.speech_execution.compile_pinned_speech` and runs the resulting graph
through the normal `V3Store.create` and `Worker` with `offline_handlers()`.
This is **not** a public API option, live/staging feature, provider claim, paid
quote, or production qualification. No changes to browser controls, production
settings, provider selection, credential access, or account-wide purchase
authorization. The synthetic purchase cohort still requires its original
compiler and does not accept this fixture variant.

## Request and result

- The ordinary V3 compiler still validates the draft and its placement/trim
  constraints. The opt-in wrapper adds a `cutline.speech.v1` request to each
  narration source only: logical source and stable utterance IDs, exact original
  UTF-8 text and digest, source character spans, a single speaker and declared
  English fixture language, Flite's pinned SLT voice/adapter, fixed native mono
  16-bit 16 kHz PCM, and explicit 3,200-native-sample join pauses (200 ms).
- Pronunciation notes, delivery overrides, model/voice selection, external
  credentials, and multilingual synthesis are not supported by this fixture.
  The saved shape records a neutral intent and an empty custom-controls list.
  Unknown or modified settings are rejected even if an outer digest is
  recalculated. Rendering never obtains or switches a key. These defaults are
  frozen for this variant, not dynamically sourced from account settings.
- Phrases follow conservative English sentence boundaries, including decimal
  and common abbreviation handling. A period on an abbreviation followed by
  more text is ambiguous; it does not force a split. Input above the 4,096-byte
  or 32-utterance fixture envelope is held, not truncated or split by shots.
  The original transcript is retained separately from each trimmed source
  span. One narration segment can cross cuts; multiple utterances can belong
  to a single take. Deliberate silence never dispatches speech.
- The immutable primary segment WAV retains the original decoded native samples
  plus declared inter-utterance silence, before any gain, time, or sample-rate
  transformation. The local tool runs to natural EOF, not a duration trim.
  The fixture bounds wall time, memory, temporary files and decoded samples;
  a take hitting the file ceiling or exceeding the configured duration is
  not accepted as complete. The metadata records the WAV checksum, exact
  decoded sample count/rate/layout, rational duration, utterance sample windows, and original
  per-take checksums. The per-take WAV containers are temporary, not separate
  retrievable assets. Mix/export outputs remain derivatives. No implicit tempo
  compression, clipping reduction on the original, or arbitrary mid-word trim.
- Decode failure, truncated/incomplete input, refused fixture takes, empty
  signal and clipping are distinct holds. A transport claiming completion
  does not prove all intended words were spoken: no ASR, voice quality,
  pronunciation, factual correctness or word/phrase alignment qualification.
  This fixture does not advertise captions as aligned; #82 owns that evidence.

## History and recovery

The opt-in graph uses `offline-compiler-speech-1`, so a previous reader holds
it rather than dropping its speech semantics. Default graph bytes, the
original compiler source, Director policy pins, the historical local handler,
and the old live provider request are unchanged. The retained predecessor
`render.py` in the test fixtures is the exact Git-source version from
`8fbcd1ac353cbd8bb147f779cda944113c8dbdfd`; existing historical inventories
still bind the same hash. The new compiler output is not installed in the
public preview, Director, timing editor, or provider purchase routes.

Persist-before-ack and downstream local resume use existing attempt fencing and
checksum-verified raw artifact reuse. After an interruption the original
producer claim is retained as interrupted. A new local completion claim
records the same immutable request and asset without synthesizing again or
creating a receipt. A trusted local recut can bind the same
original audio revision only when its exact speech request matches, regardless
of cuts or timing; a changed passage or derivative cannot masquerade as the
old raw artifact. The interruption fixture persists a real Settings change
(Kore to Aoede) and reopens the workspace without environment credentials.
It demonstrates reuse of the originally pinned fixture take outside any
credential lookup, **not** live credential recovery. An uncertain synthetic dispatch cannot be resubmitted; no transport path
reserves money or performs an automatic paid retry. Partial takes from a failed
local segment are not published as complete. Paid receipt preservation or
resuming a partially generated remote segment is not qualified by this change.

## Verification

`tests/test_v3_pinned_speech.py` exercises the trusted compiler, worker,
artifact database, local PCM probes, no-call refusals, restart recovery,
and existing derivative mixer with fake takes and no network. A hosted test
uses the actual locally installed Flite tool to produce and persist native
samples; this is not a live model test. Authored tests do not count as passed
until the exact candidate runs under hosted Verify.
Offline results do not establish the naturalness, pronunciation or quality
of a provider-generated voice.
