# The operations page - contract changes

ADR-027 section 3 (additive), ADR-4753.

## API

- New endpoint: `GET /v1/platform/operations` (`platform-operations`), right `platform:admin`: the items of the operations page as their writers stored them, `order=state` (the worst first) or `order=kind`, at most `limit` (1 to 500) of them, with the kept number of items per colour (`summary`), the hub's clock (`as_of`) and `truncated`.
  A colour holds until the item's `stale_at`; a reader shows the item grey from then on.
  An item dated more than one second in the future, as after the hub's clock was set back, is grey; up to one second is the difference two clocks may have.
  Its `stale_at` is `as_of`, or the time at which a writer found it so.
  An item that follows from several times is such a one when any of them is, though its `measured_at` is the oldest.
  `changed_at` of an item that ended is that end, also of one that was grey before it.
  `kind` and `state` are open codes: a client shows one it does not know with a neutral word.
- New endpoint: `POST /v1/platform/operations/search` (`platform-operations-search`), right `platform:admin`: the same answer over the items that hold `q`, chosen among all stored ones before `limit` cuts.
  `kinds`, `states` and `rules` name the codes whose words hold the text, for only the client knows its words.
  `numbered` is new and optional: `q` as a name and its bare number (`value.number`) where it reads like the client's label of one; a hit of either counts.
  An older hub refuses it with `400 request_invalid`, so a client sends it only for such a text.
  It reads only and answers in the form of the `GET`; `GET /v1/platform/operations` itself takes no search text.
  A client that gets `404 not_found` from an older hub reads the whole list and offers no search.
- The kinds `hub_env` and `live_tests` are the registered operations sources (ADR-4755), one item each with the state of its worst stored result; `value.result` names that result where the source has several.
- The kind `alert` is a firing series of an alert rule (ADR-4754): `ref` is the rule, `value` has `since`, `labels`, `device_name` and, where more series fire than the hub lists, `more`.
  The kind `alerts` is the evaluation itself: `ok` while every rule the hub measures was judged and nothing fires, `unknown` while the evaluation of one of these rules does not hold, `not_judged` with `value` `{not_judged, rules}` while such rules had no data and were not judged, absent while alerts fire and every such rule was judged.
  `value.elsewhere` is in every state the number of rules the hub does not measure itself; they decide nothing about the state.
- `value` is one of the closed forms of the schema, one per kind that stores figures (`device`, `hub`, `volume`, `backup`, `subscriptions`, a source, `alert`, `alerts`) and the empty one; a writer that stores a further figure adds its form here first.

## Live channel

New frame `platform_operations` of `GET /v1/stream`, `{}`: an item changed or was measured again, the client reads the endpoint again.
Only platform admins get it, the people who may read the endpoint.

## Audit

- New action `read.platform.operations` with an empty detail.
- New action `ops.log_access` with `{state, from_state}`: the log store answers the hub's login otherwise than before.

## Data

Migration `20261231113500_ops_item`: the table `hub.ops_item`, structure only.
Migration `20270102165100_ops_item_latest_at`: the column `latest_at`, the newest time an item was found from; no answer has it.
Migration `20270101060003_ops_item_lock_order`: takes the locks of this release's migrations together, with the table `hub.ops_item`; it changes no schema.
Migration `20270101103000_audit_wait_operations_search`: the check of `hub.audit_read_wait` admits the write log's rows of the search.

Rollout: the hub with its migration, then the web client and the agent tool, which need the endpoint.
