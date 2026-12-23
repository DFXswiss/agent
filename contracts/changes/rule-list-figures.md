# The figures of the list of automation rules

Additive change of one answer of work management (ADR-906 section 8 and invariant 7), so that a page of rules shows
the hub's figures instead of counting the rows it holds.

- `api/org-rules.response.json`: required `figures {enabled, disabled, archived}`, the rules of the list's scope by
  state - the organization's, or with `topic` the topic's and those of the whole organization -, the same on every page
  of the scope, archived or not, and counted in the same statement as the rows.
- `api/org-rules.response.json`: required `full`, true while the organization holds 200 rules that are not archived or
  2000 in all, counted over the whole organization also with `topic`; a new rule is then refused `413 quota_exceeded`.

An older client reads both as unknown fields it ignores.
The agent tool's `automation list` names them as the hub's first page gives them, and null from a hub of before them.
