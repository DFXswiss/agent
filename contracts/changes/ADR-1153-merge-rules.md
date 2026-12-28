# ADR-1153 – when the hub merges is a setting

Contract change of the amendment of 2026-12-26 of [ADR-1153](../../docs/platform/adr/1153-a-merge-never-waives-review-2-or-its-fixes.md) (ADR-027 section 3): when the hub merges a finished pull request is an organization's setting per repository and base, no constant of the code.
No feature switch.

## Added

- Contract: `api/org-merge-rules.request.json`, `api/org-merge-rules.response.json`
  - Added: `GET /v1/orgs/{org}/merge-rules` (read resource `org.merge_rules`): `{rules:[{repo, base, merge_after, pulls, set_by, set_at}], total, repos}`; the optional query `limit` (1 to 100) answers only the first rules
- Contract: `api/org-merge-rules-put.request.json`, `api/org-merge-rules-put.response.json`
  - Added: `PUT /v1/orgs/{org}/merge-rules` (`org:admin`, never a session): `{repo, base, merge_after, pulls}` → the answer of `GET`
- Contract: `api/INDEX.json`
  - Added: the two endpoints above, owner `ADR-1153`
- Contract: `audit/org.merge_rule.json`, `audit/read.org.merge_rules.json`, `enums/audit-actions.json`
  - Added: the audit actions `org.merge_rule` (the repository, the base and both values before and after) and `read.org.merge_rules`
- Contract: `enums/ui-views.json`
  - Added: the routes `/o/:org/settings/merge-rules` and `/o/:org/settings/merge-rules/all` (the view type of the organization's settings)
- Contract: `api/device-core-reviews.request.json`, `api/device-core-reviews.response.json`
  - Added: the optional query `follows=1` and, only in the answer to it, the field `review2_follows`: whether Review 2 of this pull request follows the hub's merge
  - A runner sends it only to a hub whose `limits.api` is 16 or newer; the answer without it is unchanged.
  - Added on 2026-12-27: the optional query `base` beside `follows`, the base branch the device judges; `review2_follows` is false when the hub keeps the pull request with another one.
  - A runner sends it only to a hub whose `limits.api` is 18 or newer; without it the answer is unchanged.

## Changed

- Contract: `api/device-state.response.json`
  - `limits.review2_after` keeps its form; its pairs come from the setting, only the rules for every pull request, and only to a device of the organization.
  - `limits.api` is 16, and 18 with the query `base`.
  - An older runner reads the field as before; for a rule for the pull requests of admins alone it holds the merge on Review 2 as without the rule.

- Contract: `api/org-merge-rules.response.json`, `api/org-merge-rules-put.request.json`, `api/org-merge-rules-put.response.json`, `audit/org.merge_rule.json` (amendment of 2026-12-27, the release gate)
  - `merge_after` takes the further value `release_gate`, for the base `main` alone and with `pulls` `all`; `main` still takes no `review1`, and `both` takes its rule back.

## Fixtures

- `api/org-merge-rules.request/`: `valid/empty.json`, `valid/preview.json`, `invalid/extra-field.json`, `invalid/limit-of-none.json`.
- `api/org-merge-rules.response/` and `api/org-merge-rules-put.response/`: `valid/basic.json`, `valid/empty.json`, `invalid/missing-pulls.json`, `invalid/unknown-timing.json`; the first also `invalid/missing-total.json`.
- `api/org-merge-rules-put.request/`: `valid/admins.json`, `valid/both.json`, `valid/release-gate.json`, `invalid/missing-base.json`, `invalid/extra-field.json`, `invalid/unknown-pulls.json`.
- `api/device-core-reviews.request/`: `valid/follows.json`, `valid/base.json`, `invalid/follows-zero.json`, `invalid/empty-base.json`; `api/device-core-reviews.response/`: `valid/follows.json`, `invalid/follows-text.json`.
- `audit/org.merge_rule/`: `valid/basic.json`, `invalid/extra-field.json`, `invalid/missing-before.json`; `audit/read.org.merge_rules/`: `valid/basic.json`, `invalid/extra-field.json`.
