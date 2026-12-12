# SUB-SHARED – contract changes

ADR-027 section 3 (additive).
ADR-703: "My subscriptions" and `agent-platform subscriptions list` show every
subscription the user's sessions may use, not only the own ones.

## API
- `GET /v1/me/subscriptions` (`api/subscriptions-list.response.json`): new optional `shared`, an array of
  `objects.json#/$defs/shared_subscription_row` - per subscription of another owner the caller's sessions may use its
  ID, `via` (pool, the organizations its use names that the caller and the owner are both active members of), its
  newest reading without the measuring device
  (`shared_subscription_reading`), `state`, `fable_state`, `mine` (the caller's own use per running window,
  `shared_subscription_window_use`), `tasks` (the caller's tasks whose workgroup the caller reads, with their sessions
  on it in the running week, at most 100 sessions) and the optional `tasks_truncated` (boolean, true when that bound
  cut them).
  No owner, no name, no address, no device.
  At most 100, newest change first; new optional `shared_truncated`
  (boolean) when that bound left some out.
- `GET /v1/me/subscriptions/summary` (`api/subscriptions-summary.response.json`, SUB-SUMMARY): the same
  subscriptions are listed and counted with the new `source` `shared`.
  (The raw route `GET
  /v1/me/subscriptions/history`, which first gave their samples as `shared`, is removed by SUB-SUMMARY.)
