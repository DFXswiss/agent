# ADR-021: Claude Code as the only agent software in v1 (KONZEPT §4)

Status: Accepted (2026-11-21). Amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (owner
decision 12.12.2026): Codex (`codex-app-server`) and the Antigravity CLI `agy` (`antigravity-cli`) are allowed as
further agent software next to Claude Code (section "Amendment of 2026-12-12").

- [KONZEPT](../KONZEPT.md): §4
- Deviates from DESIGN.md: no
- Summary: Claude Code as the only agent software in v1

## Context
KONZEPT §4: Claude Code is the only agent software in version 1; later support of other agent software is optional. The sandbox, hooks and managed settings (ADR-008) are specific to Claude Code 2.1.x.

## Decision
- v1 supports only Claude Code, pinned per golden image.
- The session record carries `agent_kind` (`claude-code`) and `agent_version`; the runner/guest encapsulate agent-specific behaviour (argv, managed settings, hooks, transcript parsing, prompt delivery) behind an `AgentDriver` interface with exactly one implementation.
- Other agent software is **not** planned for v1; adding one requires its own sandbox proof (attack suite) and an ADR.

### Amendment of 2026-12-12

Amended by ADR-1027 (owner decision 12.12.2026). Codex, run as its app server (`agent_kind` `codex-app-server`), and
the Antigravity CLI `agy` with the model Gemini 4 Neon (`agent_kind` `antigravity-cli`) are allowed as further agent
software. The rule "adding one requires its own sandbox proof and an ADR" holds for both: ADR-1027 is the ADR, and the
sandbox acceptance of this decision and of [ADR-008](008-session-isolation-in-shared-vm.md) applies to both runtimes
unchanged. Before a device may announce `agent.codex-app-server` or `agent.antigravity-cli`, each program needs:

- its version pinned per golden image (`images/versions.json`) with automatic updates switched off, the golden
  attested;
- an `AgentDriver` implementation of its own (argv, configuration, prompt delivery, event and transcript parsing), the
  interface keeping the change local to runner and guest;
- layer 1 of ADR-008: the program restricted to the platform's tools, its own shell, command execution and update
  paths switched off by root-owned configuration, and every tool call it makes decided by the guest's policy (the
  equivalent of the hooks; where the program offers no blocking hook, the guest enforces the decision on its side);
- layer 2 of ADR-008 unchanged: its own UID per session, the transient systemd unit with its hardening and limits, the
  Landlock launcher that executes only the program's own binary (and its interpreter) and writes only the session
  directory and `/tmp`, `noexec` mounts, and egress only to the guest's port 7700;
- its model endpoint is the guest's gateway, the gateway's upstream the central model relay; no provider credential
  in the VM ([ADR-538](538-a-runner-is-only-hardware.md) §3);
- its own run of the attack suite (ATK) as a gate, for the program and for every upgrade of it.

Amended 2026-12-14 by ADR-1027 (owner decision 14.12.2026, section "Amendment (2026-12-14, pull request #1069)"):
for the second program the gateway's upstream is the first program's dual path - the central model relay while one
is online, else the direct provisioning of the gateway - and still no provider credential is in the program's
sandbox; every other point above holds.

## Consequences
Minimal scope; the interface keeps a later extension local to runner and guest without hub or API changes.

## Alternatives considered
Generic driver tables like legacy `drivers.json` (operator-configured, not provable against the sandbox requirements).

## Deviation from DESIGN.md
None (DESIGN's vendor neutrality applies to the legacy CLI; the platform is Claude-specific by KONZEPT).
