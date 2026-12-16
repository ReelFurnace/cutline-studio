# Offline Director policy witness

The two Python files here are original bytes from commit
`958fac67ab0bdd36c6e71fb1e867522f8ca0f657`. The test-only loader in
`tests/historical_director_policy.py` checks their SHA-256 digests before
binding them to their original module names. The journal bytes also match the
older da5daf2 and native inventories. Those older inventory digests are not
changed. Used only in temporary stores and predecessor tests, never at runtime.
