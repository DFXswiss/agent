# RENEWAL-CLAIM-ID – a returned claim is named

The decision is [ADR-092](../../docs/platform/adr/092-full-subscription-login-and-renewal-on-the-device.md), section 2.
ADR-027 section 2: additive, on top of [RENEWAL-CLAIM-RETURNED](RENEWAL-CLAIM-RETURNED.md).

## Added

- The answer of `POST /v1/device/renewal-claims` has the optional field `claim_id`: the identifier of the granted claim, a new one with every claim.
- The request takes the optional field `claim_id`: with `returned`, only the claim of that ID ends.

## Hub

- A return ends the claim it names, only on a record of the owner it names.
  A return that arrives after the same device claimed again changes nothing.
- Migration `20261228224638_renewal_claim_id`: `hub.renewal_claim.claim_id` (uuid, nullable, no default).

## Runner

- Both renewers name the claim they give back.

## Compatibility

- An older runner names no claim: its return ends the claim it holds, as before.
- An older hub answers no `claim_id`, so this runner sends none to it.
  A hub that was set back between the claim and its return refuses the field; the runner logs it, and the claim ends by its time.

## Fixtures

- `api/device-renewal-claims-post.request`: `valid/returned-claim.json` and `invalid/claim-id-no-uuid.json`.
- `api/device-renewal-claims-post.response`: `valid/with-claim-id.json` and `invalid/claim-id-no-uuid.json`.
