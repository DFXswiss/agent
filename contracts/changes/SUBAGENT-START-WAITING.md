# SUBAGENT-START-WAITING – contract change (a waiting start of a subagent names its reason)

ADR-027 section 3 (additive).

## MCP (`mcp/objects.json`)

- `operation_waiting.reason` adds `subagent_start`: the subagent a `subagent.request` asked for was placed on another device and does not run yet.
  `message` says why: the sentence of the hub's reason for the child, or that the other device has not reported the start yet.
  `until` is the platform's next look, so it moves with every answer; it ends nothing.
- The guest's change file is `src/agent_guest/contract_changes/SUBAGENT-START-WAITING.json` (ADR-491).
  The runner sends this reason only to a guest with that change (`guest_features.SUBAGENT_START_WAITING`); an older guest gets the `pending` answer without `waiting`, as before.

## Device state (`api/device/state.response.json`)

- `remote_children[].reason` can carry the code `access_pending`: the child has its device, and the hub has not decided its model access yet.
  The field is an open code, so no schema changes; an older runner passes the code on in the answer of `get_subagent_result`.

## API (`api/me.response.json`)

- `access_decisions` adds the optional `children` `{pending, oldest_requested_at}`: the user's subagents that wait for the first decision of their model access, and the time of the oldest one's request (null while none waits).
- For a user with a platform role it also adds `all_children` with the same two fields for the subagents of every person.
- The hub always sends `children`; an older client reads past it, and an older hub sends none.
- Fixtures: `api/me.response/valid/{access-decisions,access-decisions-platform}.json`, `invalid/access-decisions-children-missing-oldest.json`.
