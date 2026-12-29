# ADR-3478 – a merge rule says whether a repository owes the verified verdict on its heavy test rows

Contract change of [ADR-3478](../../docs/platform/adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md), amendment of 2026-12-28 (ADR-027 section 3): which repository names the verdict `heavy test rows` in its light workflow, and is held without it, is a field of the organization's merge rule, no constant of the code.
No feature switch.

## Changed

- Contract: `api/org-merge-rules.response.json`, `api/org-merge-rules-put.response.json`
  - Added: `rules[].verified_rows` (boolean)
- Contract: `api/org-merge-rules-put.request.json`
  - Added: the optional `verified_rows`; without it the stored value stays, so an older page or tool changes nothing of it
- Contract: `audit/org.merge_rule.json`
  - Added: the optional `before_verified_rows` and `verified_rows`; every new row has them, a row from before has none

## Fixtures

- `api/org-merge-rules.response/` and `api/org-merge-rules-put.response/`: `valid/basic.json` has the field, `invalid/missing-verified-rows.json`.
- `api/org-merge-rules-put.request/`: `valid/verified-rows.json`, `invalid/verified-rows-null.json`.
- `audit/org.merge_rule/`: `valid/verified-rows.json`, `invalid/verified-rows-text.json`.
