# LISTS-ELSEWHERE – the other organizations with tasks of a situation

Additive contract change (ADR-027 section 3) without a feature switch.
`GET /v1/me/attention/summary` keeps its answer.

## Added
- `GET /v1/me/attention/organizations` (`api/me-attention-organizations.request.json`, `api/me-attention-organizations.response.json`, `api/INDEX.json`): one page of at most ten organizations of the caller with tasks of a situation, without one organization, and how many they are.
- The stream frame `attention_orgs` with empty data (`ws/sse/attention_orgs.json`, `ws/sse/objects.json`, `ws/INDEX.json`), to the person whose numbers moved.
- The audit action `read.me.attention.organizations` (`audit/read.me.attention.organizations.json`, `enums/audit-actions.json`).

## Hub
- The numbers and the total are stored per person, situation and organization (KONZEPT E-101, migration `20270102011540_attention_org_total`) and counted by the job `attention.organizations` after the commit of every change.
- After a change of the person's memberships or accesses `rows` is empty and `total` null until the job counted it; `of=done` reads the rights themselves.
- `of=done` is counted while the hub answers, an open deviation from KONZEPT E-101 (part D): its day begins at the local midnight of the browser, which the hub does not store.
- The order is the newest organization first; there is none by name, which the hub holds only sealed.
- A malformed or missing parameter is `400 request_invalid` with its pointer.
- The migration `20270101060010_list_totals_lock_order` takes the locks of this release's migrations together.
  Since #5772 the step `20270101060002_pull_counted_lock_order` runs before it and before `20270101060005_core_check_lock_order` and takes their tables and `core_pull_counted`, so `20270101060002_pull_counted_lock_order` is the step before the first migration that holds a lock.

## Compatibility
- An older client works with a newer hub: it ignores the frame and never asks the route.
- The web client ships with its hub.

## Fixtures
- `me-attention-organizations.request`, `me-attention-organizations.response`, `read.me.attention.organizations` and the frame `attention-orgs`.
