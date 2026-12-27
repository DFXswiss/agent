# ADR-818 section 6, amendment 2026-12-15 – contract changes (a used-up subscription, a spread wait and the notice of an outage)

ADR-027 section 3 (additive in form; three meanings of existing fields change, named below).
Decision: `docs/platform/adr/818-the-hub-chooses-the-subscription-of-a-session.md`, section 6, "Amendment 2026-12-15".

## API (`api/objects.json`)
- `notification_kind` adds `model.access_none`: to every admin of an organization once per outage, while every subscription of the organization (its further subscriptions, the subscriptions of the second agent program it holds and the token files it is granted) is used up as a whole or exhausted or blocked by a limit the hub keeps.
  A row of it has an `org_id`, no workgroup and no task, and opens the organization's home (`target` `{kind: org, org}`).
- `notification_ref` adds the form of `model.access_none`: the earliest release of the organization's subscriptions as the hub's time text, or null while one of them has no known release.
- `notification_detail` adds `{until}` for `model.access_none`: that release, null while it is unknown.
  Fixtures: two rows of the kind in `fixtures/api/notifications-list.response/valid/every-kind.json`, one with a release and one without.
- The kind is pushed with the variant `no_access` (`web/public/sw.js`).
- The hub admits the kind in `hub.notification.kind` with hub migration `20261214221240_model_access_none`.

## Meanings that change (no change of form)
- `GET /v1/orgs/{org}/quotas`, `operator.subscriptions[].state`: a token file its device reports `usable` whose reading shows a window of the whole subscription (`five_hour`, `seven_day`) at 100 % or more is `exhausted` - until that window's reset, or with `until` null while it has no known reset.
  Before, such a file read `usable`.
- `GET /v1/me/subscriptions`, `state` and `fable_state` of a subscription: a window of the whole subscription at 100 % or more without a known reset makes it not usable with `release` null (released for an unknown time), as a used-up week of a model did for a model before.
  Before, such a subscription read usable without the switch "Fable".
- The access order of a session (`sessions[].access.wait.until` of `GET /v1/device/state`, `child_access` of a registration answer): a wait ends up to 120 s after the release it waits for, by an offset of the session's own (`agent_hub.models.access.SPREAD`).
  A wait for an access whose release nobody knows ends at the time of its next try (15 minutes), never as no access.
  A runner carries the order out unchanged: it reads the time from the order.
