# ADR-2032 (github.get_pull_request reads the pull request once) – contract changes

ADR-027 section 3 (text only).
Producer: the runner (`agent_runner.github.pulls.get_pull_request`); consumer: the guest and the session that reads the result.

## `ops/objects.json` `#/$defs/result_github_get_pull_request`

The description of `mergeable` no longer says the device reads it again after 1 s and 2 s: it is read once per operation, null while GitHub still computes it, and a session reads it again with a later operation.
The form of the result is unchanged; `mergeable` stays a boolean or null, and null never means free of conflicts.
Guest contract change `ADR-2032-READ-ONCE` (`src/agent_guest/contract_changes/ADR-2032-READ-ONCE.json`): it only moves the guest version, and no guest is gated by it, because the runner sends no new field.
