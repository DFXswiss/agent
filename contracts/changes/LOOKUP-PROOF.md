# LOOKUP-PROOF – contract changes

ADR-027 section 3 (additive).

## `api/invites-lookup.request.json`: `lookup_sig`

The lookup body may carry `lookup_sig`, the Ed25519 signature of the invitation key `sk_inv` over
`P || "invite-lookup\0" || invite_id` (04-crypto.md section 3). The hub requires it for an org invitation and checks it
when it is sent for a platform invitation; a missing or wrong proof answers `404 invite_unknown` like an unknown
invitation. The property is optional (not in `required`), so platform lookups without it stay valid. New fixtures
`fixtures/api/invites-lookup.request/valid/with-proof.json` and `invalid/short-lookup_sig.json`.

## `vectors/invite.json`: `lookup`

The section gains `lookup` (`pk_inv`, `invite_id`, `lookup_sig`, `text`) and the negatives `lookup_*` of the verifier
`verify_lookup`; the hub reference, the runner copy and the web core pass them.
