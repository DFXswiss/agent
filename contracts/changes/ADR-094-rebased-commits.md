# ADR-094 rebased commits – contract changes

ADR-027 section 3 (description text; no schema change).
Decision: ADR-094 section 6.

## `events/objects.json`: description of `separate_duties`

The description named a session that "made or pushed" a commit of the pull request.
The commits a session's
`github.rebase` wrote count for that session as well (`classes.json` lists `github.rebase` among the head-changing
types), so the text now says "made, pushed or rebased".
The schema itself is unchanged, so every fixture stays valid or
invalid for its stated reason.
