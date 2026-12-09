# Historical Store and Engine regression fixture

These three files are unchanged source bytes from GitHub main
`7d4911ee335c86933289ed2e15ee16c059f35253`, retained by the verified local
snapshot `63545c123f22f7ad47e55e05da8444129053caa5`. `sha256.json` binds the files.
They are test fixtures; never import them in the application.

The rollback tests load these exact historical Store, Engine and schema files
in an isolated Python package. Supporting modules resolve from the current
application; the tested dispatch uses an injected local callback and no provider
or media request. This establishes behavior of the historical accounting/schema
and worker exception boundary. It is not a full historical container/deployment
qualification. The host rollout fence is tested separately with fake commands.
