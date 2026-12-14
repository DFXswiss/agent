# LOOKUP-PROOF – contract changes

ADR-027 section 3: the schema change is additive; the rule that the hub answers an org invitation only with the proof
is the fix of a defect and not additive for older clients (see "Order of updates").

## `api/invites-lookup.request.json`: `lookup_sig`

The lookup body may carry `lookup_sig`, the Ed25519 signature of the invitation key `sk_inv` over
`P || "invite-lookup\0" || invite_id` (04-crypto.md section 3).
The hub requires it for an org invitation and checks it
when it is sent for a platform invitation; a missing or wrong proof answers `404 invite_unknown` like an unknown
invitation.
The property is optional (not in `required`), so platform lookups without it stay valid.
New fixtures
`fixtures/api/invites-lookup.request/valid/with-proof.json` and `invalid/short-lookup_sig.json`.

## `vectors/invite.json`: `lookup`

The section gains `lookup` (`pk_inv`, `invite_id`, `lookup_sig`, `text`) and the negatives `lookup_*` of the verifier
`verify_lookup`; the hub reference, the runner copy and the web core pass them.

## Order of updates

| Client | Hub before this change | Hub with this change |
|---|---|---|
| web app | – (served by its hub) | answered |
| runner or `agent-platform` tool before this change | answered | platform invitation answered; org invitation `404 invite_unknown` |
| runner or `agent-platform` tool with this change | `400 request_invalid` (closed request body) | answered |

The hub is updated before the runners and the `agent-platform` tool (`docs/platform/runbooks/hub-operation.md` section
1), so an updated client never meets an older hub.
A runner or `agent-platform` tool from before this change can still
look up a platform invitation, but it must be updated before it enrolls in an org (`agent-runner enroll`) or joins one
(`agent-platform org join`, or an org code at registration).
