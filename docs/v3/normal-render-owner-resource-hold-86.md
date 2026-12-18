# #86: owner Review guidance for a held Render

For a saved offline run in owner Review, the current failed Render can explain
low disk space or an unavailable render volume, a process timeout, or a missing FFmpeg feature (such as a
required filter, encoder, or demuxer).
The client accepts only a fixed allowlist, the exact server reason for the run,
and one matching failed Render node without a retained output. Cancellation,
a prior event, another node, an altered reason or any unrecognized code keeps
the existing generic behavior. Existing typed narration and Verify holds do
not change. No tool text, stderr, paths, provider actions, or new API fields
are introduced. The guidance does not perform or enable a retry or release.

Hosted coverage with an actual authenticated WSGI run injects low available
space only at Render's real disk preflight: no media is released, Review shows
the appropriate action, and the prior successful export is unchanged. The
isolated DOM harness checks both other allowed labels and mismatched data
against that real response. Actual timeout and FFmpeg capability fault/restart
fixtures are covered separately by #307 and #310. This is not a browser layout
or production deployment qualification.
