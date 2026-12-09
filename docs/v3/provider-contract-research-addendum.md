# Provider contract checks for the execution increment

Checked 9 December 2026 (Asia/Calcutta), against the public primary sources below.
These are documentation findings. No provider request, account probe or paid
generation was performed.

* [Structured outputs](https://aistudio.google.com/docs/structured-output): the
  REST Interactions example includes `Api-Revision: 2026-05-20`. This supplies a
  concrete revision candidate for adapter fixtures, not account qualification.
  The page explicitly says string-length and some uniqueness constraints are
  ignored during constrained decoding. Keep local bounded/semantic validation.
  Complex schemas may be rejected, so response-schema support still needs an
  approved real contract check before enablement.
* [Interactions overview](https://aistudio.google.com/docs/interactions-overview):
  `generateContent` remains supported. Keeping the current text endpoint while
  versioning the new response envelope is possible; a wholesale endpoint change
  is not required merely to remove the four-beat constraint.
* [Omni guide](https://aistudio.google.com/docs/omni): raw REST media belongs in
  model-output `steps[].content[]`; SDK convenience fields are not sufficient
  REST evidence. An initial URI can differ from the later inline-data poll
  response, so preserve the initial accepted receipt and media locator.
  Interaction completion and file `ACTIVE` readiness are distinct checks.

The Omni page also warns against deprecated frame-control strings. Reference
roles need explicit natural-language intent and the documented request shape.
Do not silently assume that two generic image references guarantee exact first
and last frames. Unsupported or untested conditioning remains a hold.

The reference API page for create-interaction was unavailable through the
retrieval tool during this check. The documented guide examples therefore do
not resolve every request-field constraint, billing uncertainty or account
restriction. The original dossier's unresolved items remain open unless an
individually identified new check supplies their evidence.
