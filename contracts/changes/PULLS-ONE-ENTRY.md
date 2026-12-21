# PULLS-ONE-ENTRY – one entry "Pull Requests" with one repository's open pull requests

Contract change of the owner's decision of 2026-12-19 (ADR-027 section 3; [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 5): the open pull request overview becomes the landing page `/o/:org/pulls`, and a repository of it opens its open pull requests inside the Agent.
No feature switch.

## Added

- Contract: `api/pulls-open-list.request.json`, `api/pulls-open-list.response.json`
  - Added: `GET /v1/orgs/{org}/pulls/open-list` (read resource `org.pull_open_list`): `{repo, open, pulls:[{number, title, author, draft, base, release, created_at, updated_at, ignored}], more, next}`, one page of at most 50 of exactly the pull requests the count of `open-counts` counts for one repository of the setting.
- Contract: `api/INDEX.json`
  - Added: the endpoint above, owner `ADR-1516`.
- Contract: `audit/read.org.pull_open_list.json`, `enums/audit-actions.json`
  - Added: the audit action `read.org.pull_open_list`.
- Contract: `enums/ui-views.json`
  - Added: the routes `/o/:org/pulls/repos` and `/o/:org/pulls/repos/:owner/:name` (view type `pulls`).

## Changed

- Contract: `api/pulls-open-counts.request.json`
  - Added: the optional query parameter `person` (a user ID): the counts of that responsible person only (ADR-1516 section 6); without it the answer is as before.
- Contract: `api/pulls-open-list.request.json`
  - Added: the optional query parameter `person`, the same filter.

No field of an existing answer changes, and a request without `person` answers as before.
The routes `/o/:org/open-pulls` and `/o/:org/open-pulls/all` stay in `enums/ui-views.json`: they exist and lead to their new addresses.

## Fixtures

- `api/pulls-open-list.request/valid/first.json`, `valid/after.json`, `invalid/missing-repo.json`, `invalid/extra-field.json`.
- `api/pulls-open-list.response/valid/basic.json`, `valid/uncounted.json`, `invalid/task-field.json`, `invalid/missing-next.json`.
- `audit/read.org.pull_open_list/valid/basic.json`, `invalid/extra-field.json`.
- `api/pulls-open-counts.request/valid/person.json`, `invalid/person-not-an-id.json`; `api/pulls-open-list.request/valid/person.json`.
