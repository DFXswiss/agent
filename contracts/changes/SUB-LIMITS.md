# SUB-LIMITS – contract changes

ADR-027 section 3 (additive).
The hub keeps every limit it made of a subscription and every observation of a session's gateway that made one (ADR-818 section 6), but no page and no tool showed them: the owner of a subscription had to read the database to learn when it was refused and with which answer.

## API (`api/INDEX.json`, section 4.8 of 03-api.md)
- Endpoint: `GET /v1/subscriptions/{id}/limits` (`subscription-limits`)
  - Right: `user`, only the owner of the record (as `GET /v1/subscriptions/{id}`); any other caller gets `404 not_found`
  - Purpose: the history of the limits of one own subscription record, newest first, read from the database at request time

- New `api/subscription-limits.request.json` (`cursor`) and `api/subscription-limits.response.json` (`subscription_id`, `primary`, `version`, `at`, `limits`, `next_cursor`).
- A page holds at most 50 limits; `next_cursor` asks for the older ones and is null on the last page.
- Each limit names its `kind`, `at`, `until`, `model`, `reason`, the record version it was made for (`identity`) and the `status` of the observation that made it.
- The status is that of a refusal of the same session and access at the same time, kept in the same push as the limit, the one whose effect is the limit's kind first; a `success` row of the same push is never taken, and a refusal of the runner's own check (`runner_refused`) has none.
- The provider's error text is stored nowhere and is not part of the answer.
- `end` names what ended the limit (`until`, `reading`, `success`, `version`) and when; it is null while the limit holds.
- An end by a new version of the record has a time only while the record's version is the next one after the limit's; an older step of the version has none.
- That holds for an end the hub infers from a version; an `exhausted` mark a new version ended keeps the time of that write, or the mark's own `at` when that is later (`ended_by` `version`), also after later versions (ADR-818 §6 amendment 2026-12-17).
- `other_version` (no time): the limit was made for a version the record does not hold - a greater one, one that is no plain version number, or an older one when the record's current version was written before the limit was made - so it does not hold, as the hub decides with it.
- `readable` tells whether the caller reads the session's workgroup, as `by_session` of `GET /v1/me/subscriptions/usage`; the workgroup, the organization and the device are named only then.

## Fixtures (`fixtures/api/`)
- `subscription-limits.request`: valid `first-page`, `next-page`; invalid `extra-field`, `cursor-not-base64url`.
- `subscription-limits.response`: valid `basic`, `empty`, `other-version`; invalid `missing-limits`, `unknown-end-cause`, `with-error-text`.

## Web
- `enums/ui-views.json`: the pattern `/subscriptions/limits/:subscription` of the view type `settings`, the type of `/subscriptions`, so the UI health report names the page "Refusals and limits" instead of counting it as `other`.
  The list of view types does not change.

## Audit
Action `read.subscription.limits` (group `read`), detail empty.

No event, outbox, device-state or schema change.
