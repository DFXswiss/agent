# ADR-431: An explicitly selected Codex task uses the existing guest sandbox and the owner's OpenAI API key

Status: Proposed (2026-12-02; no released golden image is attested by this decision)

- [KONZEPT](../KONZEPT.md): [§3 point 5](../KONZEPT.md#k-3-b5), [E-46](../KONZEPT.md#e-46), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A task may explicitly select the pinned Codex app-server runtime on an attested guest image; the existing task trust route supplies only the task owner's centrally E2EE-stored OpenAI API key to the peer-bound model gateway, while Claude remains the default and every unavailable or untrusted Codex route fails closed

## Decision

- The public task and guest selector is `agent_kind`: omission or `claude-code` means Claude, and
  `codex-app-server` means the pinned Codex runtime. The hub places a Codex task only on a device that announces
  `agent.codex-app-server` (every placement: creation, retry, follow-up, wake of a watched link, reschedule and
  failover). The runner runs Codex only when the hub's `agent_kind` and the task's origin agree: the oldest verified
  `task.meta` of the task, whose author acts for the task's owner in the verified org log (the owner or the owner's own
  agent), carries the same value. A hub field, a later metadata edit or a missing origin cannot select Codex; for a
  Claude Code task such an origin never refuses anything. The guest refuses Codex without the attested runtime of its
  build manifest. The hub refuses captured, started, orchestrator and analysis Codex tasks at `/agent_kind`, and a
  model for a Codex task (`POST /v1/tasks` and `PUT /v1/tasks/{task}/model`) at `/model_id`.
- The hub decides the model access of a Codex session like every other one (ADR-818): its one access is the
  owner's own `openai_api_key` record as the kind `api_key`, on the OpenAI default of the hub's model catalog
  (`access.openai_api_key.default`), which the device state sends as the session's model; without that record or
  without an enabled OpenAI route the session gets no access. The runner checks the order and chooses nothing: an
  order of another kind, a model its catalog does not allow for the OpenAI route, or a route mismatch is refused
  (`order_invalid`, `model_not_served`). A Codex session binds no provider family (ADR-791 names none for OpenAI).
- Codex runs in the existing per-session systemd, Landlock and nftables sandbox, through the existing session manager,
  prompt registry, journal, stop and interrupt paths. Its fixed root-owned configuration uses stdio, the Responses
  wire, `http://127.0.0.1:7700/model/v1`, no WebSockets and only the peer-UID-bound session token. No OpenAI secret,
  generic shell or request-chosen executable enters the sandbox.
- The runner opens only the task owner's `openai_api_key` credential from central E2EE credential storage and
  provisions it to the session's model gateway in the VM, as it does for the Anthropic credentials today. It never
  falls back to an organization, operator, spend or Claude credential; model allow-list, stateless streaming,
  `store=false`, turn confirmation, audit and revocation rules remain those of the existing gateway. A withdrawal
  always replaces what the gateway holds.
- The route reuses `hub.session.agent_kind`, the encrypted `task.meta.agent_kind` and the existing `openai_api_key`
  credential record. The runner keeps the oldest verified `task.meta` of a task, by its signed header, in
  `runner.profile_event.origin_*` (migration `20261210231117_task_route_origin`) so later title changes cannot replace
  it; a row from before that migration keeps no origin and its task runs the default runtime. The pinned app-server
  capability lives in the root-owned guest build manifest, and the runner announces `agent.codex-app-server` only
  while the ready golden's receipt attests it; whether Codex is offered is the hub's decision (its catalog).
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
4. The integrated branch records its guest contract change with `scripts/guest_version.py --record NAME --summary`
   (ADR-491) and records the exact final contract, guest, runner and web test results. Until all evidence exists,
   Codex stays unavailable and the draft stays a draft.

## Open owner decisions

This decision stays Proposed until the owner decides: rule E-62 (ADR-538) forbids a runner device to open a model
credential, which this route does until the central model relay (ADR-538 step P3) carries it; K-4-B1 (ADR-021, R-4.1)
names Claude Code as the only agent software of v1; and ADR-791 knows no OpenAI provider family.

## Consequences

Claude and old signed routes remain compatible because omission still means `claude-code`. A selected Codex task never
silently changes runtime when capability or credential state changes. Every golden installs and probes the pinned
Codex CLI and records the attestation in its build manifest; the remaining production path is the sandbox acceptance
of ADR-021 for that runtime on a released golden, which this decision does not provide.
