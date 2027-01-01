# The operations page - contract changes

ADR-027 section 3 (additive), ADR-4753.

## API

- New endpoint: `GET /v1/platform/operations` (`platform-operations`), right `platform:admin`: the items of the operations page as their writers stored them, `order=state` (the worst first) or `order=kind`, at most `limit` (1 to 500) of them, with the kept number of items per colour (`summary`), the hub's clock (`as_of`) and `truncated`.
  A colour holds until the item's `stale_at`; a reader shows the item grey from then on.
  `kind` and `state` are open codes: a client shows one it does not know with a neutral word.
- The kinds `hub_env` and `live_tests` are the registered operations sources (ADR-4755), one item each with the state of its worst stored result; `value.result` names that result where the source has several.
- The kind `alert` is a firing series of an alert rule (ADR-4754): `ref` is the rule, `value` has `since`, `labels`, `device_name` and, where more series fire than the hub lists, `more`.
  The kind `alerts` is the evaluation itself: `ok` while every rule the hub measures was judged and nothing fires, `unknown` while no evaluation holds, `not_judged` with `value` `{not_judged, rules}` while such rules had no data and were not judged, absent while alerts fire and every such rule was judged.
  `value.elsewhere` is in every state the number of rules the hub does not measure itself; they decide nothing about the state.
- `value` is one of the closed forms of the schema, one per kind that stores figures (`device`, `hub`, `volume`, `backup`, `subscriptions`, a source, `alert`, `alerts`) and the empty one; a writer that stores a further figure adds its form here first.

## Live channel

New frame `platform_operations` of `GET /v1/stream`, `{}`: an item changed or was measured again, the client reads the endpoint again.
Only people with a live platform role get it.

## Audit

- New action `read.platform.operations` with an empty detail.
- New action `ops.log_access` with `{state, from_state}`: the log store answers the hub's login otherwise than before.

## Data

Migration `20261231113500_ops_item`: the table `hub.ops_item`, structure only.

Rollout: the hub with its migration, then the web client and the agent tool, which need the endpoint.
