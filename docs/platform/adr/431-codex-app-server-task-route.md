# ADR-431: An explicitly selected Codex task uses the existing guest sandbox and the owner's OpenAI API key

Status: Proposed (2026-12-02; no released golden image is attested by this decision)

- [KONZEPT](../KONZEPT.md): [§3 point 5](../KONZEPT.md#k-3-b5), [E-46](../KONZEPT.md#e-46), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A task may explicitly select the pinned Codex app-server runtime on an attested guest image; the existing task trust route supplies only the task owner's centrally E2EE-stored OpenAI API key to the peer-bound model gateway, while Claude remains the default and every unavailable or untrusted Codex route fails closed

## Decision

- The public task and guest selector is `agent_kind`: omission or `claude-code` means Claude, and
  `codex-app-server` means the pinned Codex runtime. The runner accepts Codex only when the starter-signed encrypted
  initial `task.meta` carries the same value and the chosen device advertises `agent.codex-app-server`; a hub field,
  later metadata edit or missing attested image cannot select it or cause a Claude fallback. The hub refuses captured,
  started, orchestrator and analysis Codex tasks at `/agent_kind`, and a Codex task with `model_id` at `/model_id`.
- Codex runs in the existing per-session systemd, Landlock and nftables sandbox, through the existing session manager,
  prompt registry, journal, stop and interrupt paths. Its fixed root-owned configuration uses stdio, the Responses
  wire, `http://127.0.0.1:7700/model/v1`, no WebSockets and only the peer-UID-bound session token. No OpenAI secret,
  generic shell or request-chosen executable enters the sandbox.
- The model gateway opens only the task owner's `openai_api_key` credential from central E2EE credential storage. It
  never falls back to an organization, operator, spend or Claude credential; model allow-list, stateless streaming,
  `store=false`, turn confirmation, audit and revocation rules remain those of the existing gateway.
- The route reuses `hub.session.agent_kind`, the encrypted `task.meta.agent_kind` and the existing `openai_api_key`
  credential record. The runner persists the original signed `task.meta` in `runner.profile_event.origin_author_sig`
  and `runner.profile_event.origin_sealed` so later title changes cannot replace it. The pinned app-server capability
  lives in the root-owned guest build manifest.
- An OpenAI API key authorizes API usage, not a hosted ChatGPT plan. Using a hosted ChatGPT plan requires prior
  enrollment under OpenAI's official open-source token-sharing program:
  <https://developers.openai.com/siwc/token-sharing-open-source>.

## Expected proof before enablement

1. Contract and guest gateway suites accept the strict `oneOf` credential schema and reject unsupported schema
   keywords, unknown runtimes, cross-wire requests, storage, WebSockets, prior-response routing and missing attestation.
2. Hermetic lifecycle tests prove two ordered prompts on one app-server thread, authorization before the first gateway
   byte, normalized output, interrupt, stop, process death and active-session credential withdrawal, with no network or
   real key.
3. The final golden-image lane installs and hashes Codex CLI 0.166.0, records the manifest capability, re-runs the
   sandbox acceptance of ADR-021 and proves the real confined handshake against the local fake Responses endpoint.
   Only that lane may announce `agent.codex-app-server`; this ADR and its hermetic tests do not certify a release.
4. The integrated branch bumps the guest version with `scripts/guest_version.py --bump` and records the exact final
   contract, guest, runner and web test results. Until all evidence exists, Codex stays unavailable and the draft stays
   a draft.

## Consequences

Claude and old signed routes remain compatible because omission still means `claude-code`. A selected Codex task never
silently changes runtime when capability or credential state changes. The remaining production path is the independent
golden-image installation, attestation and sandbox proof; it is deliberately not completed here.
