# A login says that it waits for its turn (2027-01-02) – contract changes

ADR-027 section 3: additive.
`requests/claude.login.response.json` and `requests/program.login.response.json`: the `stage` of `progress` gets the value `waiting`.

A device runs at most three automated logins at the same time.
A login that finds no free place answers `waiting` before its program starts, only for a root with `extended`; `browser_started` follows when its turn comes.

**Order of the rollout**: the hub and its web client first, then the runners, as with every release.
A client that does not know the value refuses that one response; the login itself goes on.
