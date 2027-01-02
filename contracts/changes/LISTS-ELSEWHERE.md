# LISTS-ELSEWHERE – the other organizations with tasks of a situation

Additive contract change (ADR-027 section 3) without a feature switch.
`GET /v1/me/attention/summary` keeps its answer.

## Added
- `GET /v1/me/attention/organizations` (`api/me-attention-organizations.request.json`, `api/me-attention-organizations.response.json`, `api/INDEX.json`): one page of at most ten organizations of the caller with tasks of a situation, without one organization, and how many they are.
- The stream frame `attention_orgs` with empty data (`ws/sse/attention_orgs.json`, `ws/sse/objects.json`, `ws/INDEX.json`), to the person whose numbers moved or whose rights changed, then also when every number is the one before.
- The audit action `read.me.attention.organizations` (`audit/read.me.attention.organizations.json`, `enums/audit-actions.json`).

## Hub
- The numbers and the total are stored per person, situation and organization (KONZEPT E-101, migration `20270102011540_attention_org_total`) and counted by the job `attention.organizations` after the commit of every change.
- After a change of the person's memberships or accesses `rows` is empty and `total` null until the job counted it.
- `of=done` was counted while the hub answered until [LISTS-FOLLOW-UP](LISTS-FOLLOW-UP.md), which stores it per start of the day, from the first request with this start on.
- The order is the newest organization first, since LISTS-FOLLOW-UP also the most tasks first; there is none by name, which the hub holds only sealed.
- A malformed or missing parameter is `400 request_invalid` with its pointer.
- The migration `20270101060010_list_totals_lock_order` takes the locks of this release's migrations together, before the first of them holds one.

## Compatibility
- An older client works with a newer hub: it ignores the frame and never asks the route.
- The web client ships with its hub.

## Fixtures
- `me-attention-organizations.request`, `me-attention-organizations.response`, `read.me.attention.organizations` and the frame `attention-orgs`.
