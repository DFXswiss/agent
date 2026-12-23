# SUBSCRIPTION-ADDRESS – The address of a subscription, sealed for the organization's members

Additive contract change (ADR-027 section 3) of the amendment of 2026-12-23 to
[ADR-1892](../../docs/platform/adr/1892-subscriptions-owned-by-an-organization.md) (owner order of 2026-12-23: every
subscription is titled with its e-mail address; "Name noch nicht bekannt" is not allowed).

## Events (`events/`)

- New: `subscription.address` (`body_subscription_address`: `{email}`, the pattern and length of the address of
  `credentials/claude_subscription.json`), organization scope, right `org_member` in the matrix (narrowed by the
  hub's check of the writer below), header
  `wg` and `task` empty, `ref` the subscription's record ID (a UUID).
  Entered in `enums/event-kinds.json`, `events/kinds.json`, `common.json` (`event_kind` and the header's `kind`), the
  vectors `vectors/log-events.json` (`matrix`, regenerated) and `vectors/features/kinds.json` (`resync.on` and
  `resync.off`: the kind belongs to no feature), the kind tables of the hub, the runner and the web client and
  `OTHER_KINDS` of `web/src/core/store/focus.ts`.
  Not pulled by a device (`device_pull` false; `agent_hub.device.pull.ORG_KINDS` does not name it).
  Fixtures `valid/{basic,subdomain}.json`, `invalid/{missing-email,no-at,extra-field,two-lines}.json`.
- The hub checks the writer on receipt (`agent_hub.events.addresses`, for every way into `hub.event`): only an author
  who may open the record its `ref` names in `hub.credential` - an active admin of the event's organization for a
  record that organization owns, the owner or an agent of the owner for a person's record (the operator for one of
  its pool) -, and at most 10 such events per record and organization scope; anything else is `403 forbidden` (an
  existing code; no new error code, no new detail).
- A reader checks the author once more: the newest verified event of a `ref` only from an active admin of the scope's
  organization for a subscription the organization owns, the owner (or an agent of the owner) for a person's, a holder
  of the platform role `operator` by the verified platform log for one of the operator's pool.
  Whether a row is an organization's, a person's or the pool's it takes from the hub's `owner_id`, as the grouping of
  ADR-754 does: for that fact the reader relies on the hub.
  The web and the agent tool read the newest 5 pages of 1000 events of the kind per organization, which the hub's bound
  per record keeps a flood from filling.
- A pool row in an organization the operator is no member of cannot get an address: an organization's scope has no
  public key a non-member could seal to, and the hub takes events only from members.
  The row names the step that works (an admin invites the operator).
  While the writes of the kind are stopped (ADR-1892 section 6b), it says that the operator is no member of the
  organization, so the address cannot be stored there.

## Endpoint (`api/org-subscriptions.*`)

- `GET /v1/orgs/{org}/subscriptions` takes the optional query `records=sealed` (any other value `400 request_invalid`
  with the pointer `/records`) and then answers `records`: every `claude_subscription` record of the organization
  sealed as stored, `{id, record}` by ID, at most 200 (one statement, `orgowned.SEALED`).
  An admin's client opens them with one request to seal their addresses for the members, instead of one
  `GET /v1/subscriptions/{id}` per record.
  While the writes of the kind are stopped (ADR-1892 section 6b), no client asks `records=sealed` and none seals the
  addresses.
  Without the query the answer is unchanged.
- Fixtures `api/org-subscriptions.request/{valid/records-sealed,invalid/records-other}.json`,
  `api/org-subscriptions.response/{valid/with-records,invalid/records-without-id}.json`.

## Compatibility

- An older hub refuses the kind (`kind_not_allowed`): the web then shows that the address is missing, with the step
  that repairs it, and writes it again on the next sign-in after the hub's release.
  While the writes of the kind are stopped (ADR-1892 section 6b), no client sends it, and the row names no step.
- An older web client and agent tool do not know the kind and do not read it; a resync of an older web client names
  the kinds it knows.
- No audit action or migration changes; `POST /v1/events` and `GET /v1/scopes/{scope}/events` take one more kind.
  An older hub answers `records=sealed` with `400 request_invalid`: the admin's client then writes no address of the
  organization's records, which their rows say with the repair.
  While the writes of the kind are stopped (ADR-1892 section 6b), no client asks `records=sealed`, and the rows name
  no step.
- The agent tool names every subscription by the same rule (`title`, `email`, `address_missing` in `subscriptions
  list`, `summary`, `usage`, `session show`, `task usage`; `agent_platform/subaddresses.py`); the shared entries of
  `subscriptions list` no longer carry `owner`, the owner's member name.
- No guest, runner or MCP contract change: the runner's kind table only mirrors the matrix (the runner never receives
  the kind), so no runner raise.
