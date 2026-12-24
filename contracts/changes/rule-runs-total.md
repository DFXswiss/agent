# The total of the runs of an automation rule

Additive change of one answer of work management (ADR-906 section 8 and invariant 7), so that the page of a rule names
the hub's total of its runs instead of counting the rows it holds.

- `api/org-rule-runs.response.json`: required `total`, the runs of the rule on the tasks of the named workgroup, the
  same on every page and counted in the same statement as the rows; bounded: the hub counts at most 10001 runs, so
  10001 means more than 10000 (`maximum` 10001).

An older client reads `total` as an unknown field it ignores.
The agent tool's `automation runs` names `total` as the hub's first page gives it, and null from a hub of before it or
for a value outside 0 to 10001.
