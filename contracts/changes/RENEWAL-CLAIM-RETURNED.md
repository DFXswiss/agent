# RENEWAL-CLAIM-RETURNED – a claim is for one login and can be given back

The decision is [ADR-092](../../docs/platform/adr/092-full-subscription-login-and-renewal-on-the-device.md), section 2.
ADR-027 section 2: additive, on top of [PR-3714](PR-3714.md).

## Added

- `POST /v1/device/renewal-claims` takes the optional field `returned` with the one value `true`: the device gives its claim back, because its request brought no new login or was not made.
  The answer is `claimed: false`.

## Hub

- A claim allows the write of a renewal only while the record holds the login it was given for; before, it allowed any write of the record for 7 days.
- No other device gets a claim for 24 hours while the one before neither ended nor was given back; before, after 15 minutes.
- `quota` with `unopened` is taken from every device that is eligible for the owner, not from the elected one alone.
- No migration: `hub.renewal_claim.version` names the version that holds the login.
  The previous hub code runs on the same rows; it moves no claim on, so a claim ends earlier while both run.
- `PUT /v1/subscriptions/{id}` with `use` no longer answers `409 conflict` with reason `in_use` for a running renewal ([PR-3853](PR-3853.md)): a claim holds back devices, never a person.
  The web and the agent tool keep their words for that answer of an older hub.

## Runner

- Both renewers give a claim back after a request without a new login.
- A round begun before the hub was replaced claims once the state it reads right before the request announces the claims.
- After a version conflict a renewal is written only over the login it was made of.
- The device the hub names renews a person's primary login of the first program also when it is no central executor.
- A waiting renewal of a primary record whose owner chose its use is written by the ID of the record.

## Compatibility

- An older runner with this hub gives nothing back: after a failed request the next elected device waits up to 24 hours, the same device does not.
- This runner with a hub of PR-3714: that hub refuses the field, the runner logs it, and the claim ends by its time.
- An older runner loses a renewal that is under way while the owner chooses the use of the primary record; the owner logs in again.

## Fixtures

- `api/device-renewal-claims-post.request`: `valid/returned.json` and `invalid/returned-false.json`.
