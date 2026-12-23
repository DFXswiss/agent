# SUBSCRIPTION-ADDRESS – The address of a subscription, sealed for the organization's members

Additive contract change (ADR-027 section 3) of the amendment of 2026-12-23 to
[ADR-1892](../../docs/platform/adr/1892-subscriptions-owned-by-an-organization.md) (owner order of 2026-12-23: every
subscription is titled with its e-mail address; "Name noch nicht bekannt" is not allowed).

## Events (`events/`)

- New: `subscription.address` (`body_subscription_address`: `{email}`, the pattern and length of the address of
  `credentials/claude_subscription.json`), organization scope, authored by any member (right `org_member`), header
  `wg` and `task` empty, `ref` the subscription's record ID (a UUID).
  Entered in `enums/event-kinds.json`, `events/kinds.json`, `common.json` (`event_kind` and the header's `kind`), the
  vectors `vectors/log-events.json` (`matrix`, regenerated) and `vectors/features/kinds.json` (`resync.on` and
  `resync.off`: the kind belongs to no feature), the kind tables of the hub, the runner and the web client and
  `OTHER_KINDS` of `web/src/core/store/focus.ts`.
  Not pulled by a device (`device_pull` false; `agent_hub.device.pull.ORG_KINDS` does not name it).
  Fixtures `valid/{basic,subdomain}.json`, `invalid/{missing-email,no-at,extra-field,two-lines}.json`.
- The hub accepts it from every member; whom a reader trusts is the client's rule: the newest verified event of a
  `ref` whose author may open the record - an active admin of the scope's organization for a subscription the
  organization owns, the owner (or an agent of the owner) for a person's, a holder of the platform role `operator` by
  the verified platform log for one of the operator's pool whose owner the hub does not name.

## Compatibility

- An older hub refuses the kind (`kind_not_allowed`): the web then shows that the address is missing, with the step
  that repairs it, and writes it again on the next sign-in after the hub's release.
- An older web client and agent tool do not know the kind and do not read it; a resync of an older web client names
  the kinds it knows.
- No endpoint, request or response body, audit action or migration changes; `POST /v1/events` and
  `GET /v1/scopes/{scope}/events` take one more kind.
- No guest, runner or MCP contract change: the runner's kind table only mirrors the matrix (the runner never receives
  the kind), so no runner raise.
