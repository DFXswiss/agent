# The figures of the list of automation rules

Additive change of one answer of work management (ADR-906 section 8 and invariant 7), so that a page of rules shows
the hub's figures instead of counting the rows it holds.

- `api/org-rules.response.json`: required `figures {enabled, disabled, archived}`, the rules of the list's scope by
  state - the organization's, or with `topic` the topic's and those of the whole organization -, the same on every page
  of the scope, archived or not, and counted in the same statement as the rows.
- `api/org-rules.response.json`: required `figures.live`, the rules of the scope that are not archived - the total of
  its list of live rules, which the web names in its link "Show all {n}" -, counted in the same statement; a reader
  never adds `enabled` and `disabled` up.
- `api/org-rules.response.json`: required `full`, true while the organization holds 200 rules that are not archived or
  2000 in all, counted over the whole organization also with `topic`; a new rule is then refused `413 quota_exceeded`.
- `api/org-rules.response.json`: required `full_reason`, the bound that is reached - `live` (200 not archived;
  archiving one frees a place) or `stored` (2000 in all, archived ones included; archiving frees none, also when both
  are reached) -, null while `full` is false.
- `PUT /v1/orgs/{org}/rules/{rule}` of a new rule: the refusal `413 quota_exceeded` names in `detail.quota` the limit
  and usage of the bound `full_reason` names - with both bounds reached now the stored one (2000) instead of the live
  one (200); the error and the scope `object` are unchanged.

An older client reads `figures` (`enabled`, `disabled`, `archived`, `live`), `full` and `full_reason` as unknown fields
it ignores.
The agent tool's `automation list` names `figures`, `full` and `full_reason` as the hub's first page gives them, and
null from a hub of before them (`figures.live` null from a hub of before that number).
