# WS-HOURS – the token use per hour of a whole workspace

Additive contract changes (ADR-027 section 3) of [ADR-896](../../docs/platform/adr/896-workspace-members-see-the-use-of-the-workspace.md)
section 8.
The owner's order of 2026-12-12 on "My subscriptions": "Ich will hier beim Tokenverbrauch den
Gesamtverbrauch sehen, nicht nur meinen."
The hub sums; the browser draws and sums nothing.

An older client ignores the new field of `GET /v1/config`.
An older hub sends no `workspace_usage`, which every client
reads as off: the switch is the hub's (ADR-906 section 11), no client holds one of its own.

## The switch

- `api/config.response.json`: optional `features.workspace_usage` (boolean), from `src/agent_hub/features.json` (its
  line per environment is the switch's only place).
- Fixtures: `valid/features-workspace-usage.json`, `invalid/features-workspace-usage-not-boolean.json`.
- While it is off the route answers like an unknown path (`404 not_found`) and the web client draws the chart of
  SUB-HOURS as before.
  The recording of `hub.token_usage` is not behind the switch.

## API (`api/INDEX.json`, section 4.8 of 03-api.md)

| Endpoint | Right | Purpose |
|---|---|---|
| `GET /v1/orgs/{org}/usage/hours` (`org-usage-hours`) | `org:member` | per hour of a span the tokens of every session of the organization on any access, per person and per access kind |

- New `api/org-usage-hours.request.json` (`since`, `until`, `minute`: the span and hours of
  `subscriptions-usage-hours`) and `api/org-usage-hours.response.json` (`since`, `until`, `minute`, `total`,
  `hours: [{start, tokens}]`, `people: [{user_id, total, tokens[]}]`, `categories: [{category, total, tokens[]}]`,
  `people_rest`, `categories_rest`: null, or for a split with more than four lines the hub's sum of the lines after
  its first three, `{count, total, tokens[]}`, so a bar has at most four parts, one per series colour of the web theme).
- Errors are existing codes: `400 request_invalid` with the pointer of the parameter, `404 not_found` for a caller who
  is no active member, an unknown or a malformed organization.

## Fixtures (`fixtures/api/`)

- `org-usage-hours.request`: valid `day`, `half-hour-zone`; invalid `missing-since`, `minute-not-a-slot`,
  `extra-field`.
- `org-usage-hours.response`: valid `basic`, `empty`, `rest`; invalid `person-with-name`, `category-unknown`,
  `negative-tokens`, `missing-total`, `missing-rest`, `rest-of-one`.

## Audit

Action `read.org.usage.hours` (group `read`), detail empty (`audit/read.org.usage.hours.json`).

## Data

New table `hub.token_usage` (hub migration `20261212095519_token_usage`, 02-data-model.md section 2.8): every `usage`
item adds its delta per five-minute slot, session, person, access kind and model.
No event, outbox or device-state
change: the runner's `usage` item is unchanged.
