# ORG-MERGE-OWNERS – whose pull requests the hub merges at once is a setting

Contract change of the addendum of 2026-12-28 of [ADR-695](../../docs/platform/adr/695-auto-merge-per-task-and-pull-request.md) (ADR-027 section 3): the persons whose finished pull requests the hub merges at once, without the holds `not_admin`, `not_eligible` and `protected_path`, are an organization's setting, no constant of the code.
The holds `rules_mixed` and `rules_release` of [ADR-4767](ADR-4767.md) stay for them.
No feature switch.
No web page in this change: the routes and the agent tool carry the setting.

## Added

- Contract: `api/org-merge-owners.request.json`, `api/org-merge-owners.response.json`
  - Added: `GET /v1/orgs/{org}/merge-owners` (read resource `org.merge_owners`): `{owners:[{person_id, merges, counts, set_by, set_at}], total}`; the optional query `limit` (1 to 100) answers only the first persons, the current ones first
- Contract: `api/org-merge-owners-put.request.json`, `api/org-merge-owners-put.response.json`
  - Added: `PUT /v1/orgs/{org}/merge-owners` (`org:admin`, never a session): `{person_id, merges}` → the answer of `GET`; `400 params_invalid` at `/person_id` for `merges` true and a person who is no active admin of the organization
- Contract: `api/INDEX.json`
  - Added: the two endpoints above, owner `ADR-695`
- Contract: `audit/org.merge_owner.json`, `audit/read.org.merge_owners.json`, `enums/audit-actions.json`
  - Added: the audit actions `org.merge_owner` (the person and the value before and after) and `read.org.merge_owners`

## Changed

- Contract: `api/objects.json` (`merge_request.origin`), `audit/pr.merge_request.json` (`origin`)
  - The origin takes the further value `owner`: the hub's merge of a finished pull request of such a person that no task links, in the organization's default workgroup, at most once per head.
  - An older reader that does not know the value shows the request as one of the hub.
- Contract: `audit/pr.merge_held.json`
  - Also written for a core pull request of that path (`target_kind` `pull`): why its head waits and who can merge it.

## Fixtures

- `api/org-merge-owners.request/`: `valid/empty.json`, `valid/limit.json`, `invalid/limit-of-none.json`.
- `api/org-merge-owners.response/`: `valid/basic.json`, `valid/empty.json`, `invalid/missing-counts.json`, `invalid/missing-total.json`; `api/org-merge-owners-put.response/`: `valid/basic.json`, `invalid/missing-merges.json`.
- `api/org-merge-owners-put.request/`: `valid/name.json`, `valid/end.json`, `invalid/missing-merges.json`, `invalid/extra-field.json`.
- `audit/org.merge_owner/`: `valid/basic.json`, `invalid/extra-field.json`, `invalid/missing-before.json`; `audit/read.org.merge_owners/`: `valid/basic.json`, `invalid/extra-field.json`.
