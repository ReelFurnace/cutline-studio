# Runtime crash recovery: offline journal experiment (#146, #76)

The existing hosted crash observation did not restart a committed service. This test models one prospective **claim**, not a ticket or a restart. Its journal scopes a single service on one host: host-assigned deployment epoch, full container ID, and process lifetime (boot ID, PID, start ticks) are independently unique across committed deployments. A distinct invocation token cannot re-register the same incident. Claim decisions compare generation, service identity, authorization and asserted quiescence inside a SQLite write transaction. Losing the reply consumes the claim; later reauthorization does not reset it.

All measurements and authority in the tests are supplied by fixture callers. The model cannot authenticate the caller, measure spending or process death, prevent a writer from appearing, or authorize production. A real controller must obtain these independently, distinguish intentional shutdown from an unexpected crash, preserve a continuous host fence, and compare the authoritative current deployment epoch before and during a fresh paired launch. Never retry an ambiguous launch or paid operation. No watchdog, Docker policy, host helper, app imports, deployment or provider calls are included.

Run: `python -m unittest discover -s tests -p test_crash_recovery_journal_model.py -v`.
