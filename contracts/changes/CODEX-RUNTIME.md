# CODEX-RUNTIME – guest credential and model-gateway contract changes

Additive change under ADR-027 section 3.

## `guest/session-credential.request.json`

The optional `wire_api` selects `anthropic_messages` or `openai_responses`; omission keeps the existing Messages
behavior. A Responses credential is restricted to `api_key` or `subscription`, `authorization: Bearer …`, the exact
origin `https://api.openai.com`, and an empty `extra_headers` list.

## Guest model route

`POST /model/v1/responses` reuses the session token, peer ownership, active-session, confirmed-turn, capacity, model
allow-list, budget and usage-journal checks. It accepts only stateless streamed local input and returns OpenAI-shaped
errors; it does not follow redirects, forward a query, or accept a credential provisioned for another wire.

The credential and route change by itself does not expose a Codex launcher or catalogue entry and does not
provision an onboarding credential.

## Optional guest process selection

`guest/sessions-create.request.json` accepts one optional closed `agent_kind` selector: `claude-code` or
`codex-app-server`; omission keeps the existing Claude behavior. Codex reaches the guest lifecycle only when the
root-owned golden-image manifest attests the pinned capability and release digest; neither capability, executable
path nor launch expression crosses the request contract. The process receives only the peer-bound session token and
runs in the existing per-session systemd/Landlock sandbox. This does not install, publish or attest a DFX golden
image.
