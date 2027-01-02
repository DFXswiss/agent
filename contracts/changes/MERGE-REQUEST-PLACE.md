# MERGE-REQUEST-PLACE – a waiting merge request names who goes first

ADR-027 section 3 (additive), for [ADR-1660](../../docs/platform/adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "Place".

## `merge_request.waits_behind`

- `GET /v1/workgroups/{wg}/merge-requests` answers a request that is `queued` with the reason `base_place` with one more field, `waits_behind`: `{number, since, waits_since, turn_by}`.
- `number` is the pull request of the same repository and base that changes one of the same files and goes first: the one the hub takes the base into, or the one ahead in line.
- `since` is when it got that place.
- `waits_since` is when this request first waited so, and `turn_by` when its turn comes at the latest, whoever goes first then: 30 minutes later, and 30 minutes after that of each one ahead in line.
- During a merge freeze, or while the hub cannot write at GitHub, no request is claimed: `turn_by` may then lie in the past.
  The first pass afterwards gives the turn to the first one in line and sets a new `turn_by` for those behind it.
- The field is absent for every other request, from every other route, and from a hub before this change.
- The pull request that goes first may belong to a task of another workgroup of the organization: only its number and the times are answered, never its task or title.
- All four are stored values of the hub; nothing is computed for the answer.

## Clients

- The agent tool: `merge show` and `merge list` carry the field as the hub sends it.
  `pr show` reads the live merge request of a link whose `auto_merge` is `merging`, carries it as `merge_request` (`id`, `state`, `reason`, `waits_behind`) and names its reason and the pull request ahead in `auto_merge_line`.
- The web client: the card "Merge by the hub" says which pull request goes first and since when, and when this one's turn comes at the latest.

## Rollout

- The hub first; an older client keeps or ignores the field.
- A newer client with an older hub shows the reason alone, as before.
