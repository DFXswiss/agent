# ADR-1660 – a merge rule says where the light checks run on the merge result

Contract change of [ADR-1660](../../docs/platform/adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "The merge result is checked" (ADR-027 section 3, #5748): into which base the hub merges only what the light checks saw as the merge result is a field of the organization's merge rule, no constant of the code.
It is a policy setting, no feature switch.

## Changed

- Contract: `api/org-merge-rules.response.json`, `api/org-merge-rules-put.response.json`
  - Added: `rules[].merge_result` (boolean)
- Contract: `api/org-merge-rules-put.request.json`
  - Added: the optional `merge_result`; without it the stored value stays, so an older page or tool changes nothing of it
  - Added: `400 params_invalid` at `/merge_result` for true on `main`, and for true on a repository without a light workflow the hub starts (`agent_hub.coordinator.light`)
- Contract: `audit/org.merge_rule.json`
  - Added: the optional `before_merge_result` and `merge_result`; every new row has them, a row from before has none

## Migrations

- `20270102130500_merge_rule_merge_result`: the column, and its value for `develop` of `dfxswiss/agent`, which a constant of the hub named before.
- `20270101060002_core_branch_merge_rule_lock_order`: takes the tables the pending migrations of the release lock together before them, with the four that came since (`audit_read_wait`, `core_branch`, `core_merge_rule`, `notification`), and changes no schema.

## Fixtures

- `api/org-merge-rules.response/` and `api/org-merge-rules-put.response/`: `valid/basic.json` has the field, `invalid/missing-merge-result.json`.
- `api/org-merge-rules-put.request/`: `valid/merge-result.json`, `invalid/merge-result-null.json`.
- `audit/org.merge_rule/`: `valid/merge-result.json`, `invalid/merge-result-text.json`.
