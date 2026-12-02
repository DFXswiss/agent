# Codex app-server integration artifact

This artifact describes the Proposed ADR-431 integration; it does not attest a released image or live enablement.

`agent_guest.codex_stdio` remains the bounded protocol component. The guest now has a lifecycle seam that can select
Codex explicitly with the single `agent_kind` selector of `POST /v1/sessions`, start its app-server in the existing per-session transient systemd unit,
bind the stdio transport to one protocol thread, journal sequential turns and stop the same unit. Claude remains the
default. Codex is disabled unless the root-owned golden-image `build.json` contains exactly
`codex_app_server: {capability: codex-app-server-0.166.0, sha256:
94eb707605ec2646b2e05b7edf7c4e7b3ccf02b16237c34ae9beb8cfb7f810a9}`; the executable path is fixed in guest code
as `/opt/codex/codex` and is never accepted from the request or hub.

The golden definition now pins Codex 0.166.0's official aarch64 musl archive, verifies its archive digest, installs
the sole exact regular member at `/opt/codex/codex`, and records its binary digest and archive provenance. A golden
build adds `codex_app_server` with capability `codex-app-server-0.166.0` and archive sha256
`94eb707605ec2646b2e05b7edf7c4e7b3ccf02b16237c34ae9beb8cfb7f810a9` to its root-owned `build.json` only after it
has verified that install record, ownership, modes, binary digest, version and a successful `app-server --help`
probe. A deployment may enable the route only through an attested ready image and the configured model catalog.

The runner's existing live `Agent-Features` channel announces `agent.codex-app-server` only when all three local
records agree: the runner store's current `ready` golden, that exact version and Lima name in its host-side build
record, and the exact capability plus archive digest of the checkout's current Codex pins. The configured
model catalog must also have an enabled `access.openai_api_key` route (`default` present in `allowed`). The runner
rechecks the condition for every connection; a downgrade, replacement, missing or malformed record, changed pin, or
absent/disabled route silently omits the feature. The guest's independent check of the actual image remains the
runtime backstop. This advertises availability only; it does not enable a Codex session or change placement.

The lifecycle has these safeguards:

- The trusted session unit manager launches the pinned `codex app-server` binary inside both approved confinement
  layers and injects its local stdin/stdout as `StdioTransport`. The protocol component never accepts executable
  argv and never launches a child itself.
- The host runner opens only the task owner's centrally E2EE-stored `openai_api_key` and provisions it directly into
  the guest model gateway's memory. It is not a host-side credential file, Codex state or sandbox environment value;
  the gateway receives only the explicitly enabled catalog default and its allow-list.
- The root-owned Codex configuration sets the top-level `model_provider = "agent-gateway"` and fixes that provider
  to `http://127.0.0.1:7700/model/v1` on the guest's loopback model gateway, explicitly disables WebSockets,
  uses the Responses wire protocol, disables provider response storage and local response/history caching, and
  refuses any other provider. The session unit receives only the existing peer-bound platform session token; it
  receives no OpenAI API key, OAuth token, or subscription token. The gateway must reject a request that enables
  storage.
- The root-owned session base holds the generated configuration source as an ordinary 0444 file. Codex receives a
  separate 0700, session-owned `CODEX_HOME`; an ordinary 0444 target is over-mounted from the source with the
  existing `BindReadOnlyPaths` unit property. The root-owned 0711 session base prevents the session UID from
  replacing either the state directory or source, and the live read-only file mount prevents replacement of the
  target. Normal session cleanup removes both source and state.
- The selected unit changes the fixed executable, its closed environment, pipe mode, the configuration bind and
  its Landlock session rules. Its session base is Landlock-read-only while the existing `work` and `home`
  directories and the private Codex state directory are explicit read-write children. Syscall, resource and
  loopback-only policies are built by the same `sandbox.unit` path and remain unchanged. The unit exposes only the
  existing peer-bound platform session token, not Anthropic or OpenAI credentials. Image acceptance still has to
  re-certify the pinned binary and its required libraries; adding it to `ExecPaths` is not itself that proof.
- Session lifecycle owns process start, death, timeout, stop and teardown. Prompt registration supplies the
  stable prompt id; streamed `Record` output is journaled through the existing session records. No TUI delivery,
  Claude hook readiness, `.claude` transcript follower, or Claude resume id is reused as if it were Codex state.
  Codex suspend/resume, subagent and rights-profile requests are refused until they have equivalent state and policy
  contracts.
- Image acceptance must run a real confined app-server thread through two sequential authorized prompts,
  assert two distinct turn ids and ordered normalized output, exercise interrupt and process death, confirm the same
  thread id on the follow-up, and prove that approval/command/network requests are denied without execution.
- The device may announce `agent.codex-app-server` only after that image acceptance. The runtime capability in the
  root-owned manifest is deliberately not a request field and does not become an unconditional runner feature.

Protocol errors are intentionally low-detail. Logs may contain typed failure codes, request sequence numbers and
bounded ids, but never server error payloads, prompts, model output, credentials, environment values or raw stdio.
Lifecycle and protocol unit tests are hermetic: they use in-repository fake transports and a scoped fake unit runner;
they do not start a provider, use network access, install an executable or read a secret.
