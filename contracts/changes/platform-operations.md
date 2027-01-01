# The operations page - contract changes

ADR-027 section 3 (additive), ADR-4753.

## API

- New endpoint: `GET /v1/platform/operations` (`platform-operations`), right `platform:admin`: the items of the operations page as their writers stored them, `order=state` (the worst first) or `order=kind`, at most `limit` (1 to 500) of them, with the kept number of items per colour (`summary`), the hub's clock (`as_of`) and `truncated`.
  A colour holds until the item's `stale_at`; a reader shows the item grey from then on.
  `kind` and `state` are open codes: a client shows one it does not know with a neutral word.
- The kinds `hub_env` and `live_tests` are the registered operations sources (ADR-4755), one item each with the state of its worst stored result; `value.result` names that result where the source has several.
- The kind `alert` is a firing series of an alert rule (ADR-4754): `ref` is the rule, `value` has `since`, `labels`, `device_name` and, where more series fire than the hub lists, `more`.
  The kind `alerts` is the evaluation itself: `ok` while nothing fires, `unknown` when that is not known, absent while alerts fire.
- `value` is one of the closed forms of the schema, one per kind that stores figures (`device`, `hub`, `volume`, `backup`, `subscriptions`, a source, `alert`) and the empty one; a writer that stores a further figure adds its form here first.

## Live channel

New frame `platform_operations` of `GET /v1/stream`, `{}`: an item changed or was measured again, the client reads the endpoint again.
Only people with a live platform role get it.

## Audit

- New action `read.platform.operations` with an empty detail.
- New action `ops.log_access` with `{state, from_state}`: the log store answers the hub's login otherwise than before.

## Data

Migration `20261231113500_ops_item`: the table `hub.ops_item`, structure only.

Rollout: the hub with its migration, then the web client and the agent tool, which need the endpoint.
