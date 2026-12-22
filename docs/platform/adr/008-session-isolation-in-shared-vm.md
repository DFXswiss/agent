# ADR-008: Session isolation inside the workgroup VM (KONZEPT §14.2)

Status: Accepted (2026-11-21).
Amended on 2026-12-22 (owner decision): the attack suite is no required gate, section "Amendment of 2026-12-22".

- [KONZEPT](../KONZEPT.md): §3, §10, §14.2
- Deviates from DESIGN.md: no
- Summary: Session isolation inside the workgroup VM

## Context
- KONZEPT §3: one VM per workgroup and device; several tasks share the VM but run in isolated session sandboxes. §10: Claude Code must not run programs, scripts, shells, git, tests, builds or subagents, nor tamper with hooks; hooks block, the sandbox enforces.
- Spike B (Claude Code 2.1.330, Ubuntu 24.04, kernel 6.8): 27 scripted attacks from a deterministic model double and 42 tool calls of a red-teamed DeepSeek session (26 hook denies) – no breakout; 38 OS-level probes in an identical sandbox – no breakout.
  Each layer alone stopped every attack.

## Decision
Two independent layers per session (`05-runner.md` §4):
1. **Claude Code configuration**: `--restricted`, `--tools Read,Glob,Grep,Edit,Write`, deny list for all other tools, root-owned managed settings (`allowManaged*Only`, bypass and auto mode disabled, `Edit(...)` denies), HTTP hooks to the guest agent with deterministic PreToolUse policy (paths resolved with `realpath`,
   absolute and `..` glob patterns refused) and prompt-origin check in UserPromptSubmit.
2. **OS sandbox**: own UID per session, transient systemd unit with namespace/syscall/capability hardening and resource limits, Landlock launcher (exec only the Claude binary + ELF interpreter, write only own session dir and `/tmp`, connect only to port 7700), `noexec` mounts and `ExecPaths` limited to required libraries, nftables egress per UID range to `lo:7700` only.
- The guest runs as **two processes**: an unprivileged API process (user `platform`; MCP, hooks, model gateway on 127.0.0.1:7700) and a root control process (session lifecycle, tmux, recorder, transcripts, file import/export, journal, control socket).

## Consequences
- Residual risks: exec of the Claude binary itself is allowed (needed for ripgrep; a second instance gains nothing); HTTP hooks fail open in Claude Code (therefore never the only barrier;
  since ADR-064 the guest closes that path: no agent-loop request without a confirmed turn - outside the compaction window of ADR-064 section 1a, where such a request goes out with `tool_choice` `none` and only its checked answer is forwarded - and a failed decision hook ends the session); Landlock does not cover `mmap(PROT_EXEC)` (covered by noexec + ExecPaths);
  session token visible inside the sandbox (only its own events); dependency on Claude Code 2.1.x flags and keys.
- Claude Code is pinned and auto-update disabled; an upgrade passes the gate of the runbook [claude-code-upgrade-gate.md](../runbooks/claude-code-upgrade-gate.md), which no longer contains the attack suite (amendment below).

## Amendment of 2026-12-22

Owner decision of 2026-12-22: the attack suite (ATK) is not required for a Claude Code upgrade, nor for a change of the golden image, the managed settings, the harness, the sandbox code or the model gateway.

- No such change waits for a run of the attack suite, and a missing run is no review defect.
- The suite stays in the repository (`scripts/run-atk.sh`); a person may order a run at any time.
- Both layers of this decision and every other step of the upgrade gate stay as they are.
- Accepted risk: a new Claude Code version that weakens one of the layers is found only by the remaining steps - the golden's smoke tests and sandbox self-test, the Linux guest suite and the model-double E2E.
- The run that [ADR-021](021-single-agent-software-v1.md) requires of each further agent program (`images/atk-gate.json`) is not part of this amendment.

## Alternatives considered
bubblewrap (blocked by Ubuntu unprivileged-userns restriction), rootless containers (need user namespaces), AppArmor per session (root-loaded profiles, no session dynamics), seccomp alone (cannot filter paths), VM per session (RAM cost ~1 GB each, start time).

## Deviation from DESIGN.md
None (DESIGN does not claim a sandbox; `docs/issue-coordinator.md` "not claimed").
