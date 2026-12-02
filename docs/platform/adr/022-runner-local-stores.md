# ADR-022: Runner and guest local stores

Status: Accepted (2026-11-21)

- [KONZEPT](../KONZEPT.md): §6
- Deviates from DESIGN.md: no

## Context
KONZEPT §6: all relevant events are stored immediately and locally on the execution device. The `agent` repository uses a local PostgreSQL cluster (`agent_cli.pg`: loopback only, own port, trust auth, identity file outside the DB). Spike B's guest used SQLite. The VM boot path must stay small (ADR-009).

## Decision
- **Runner host**: own PostgreSQL cluster under `$AGENT_RUNNER_HOME/pg` (default `~/.local/share/agent-runner`), managed with the `agent_cli.pg` pattern, schema `runner` (`02-data-model.md` §4). Device identity in `device.json` + `keys/device.key` (0600), outside the database. Scope keys at rest encrypted with a storage key derived from the device seed.
- **Guest**: SQLite journal `/var/lib/agent-guest/journal.db` (owner root control process, 0600), stdlib only; records pruned 24 h after runner acknowledgement.
- Never shares data directories, ports or launchd labels with an existing `agent` installation.

## Consequences
- An event is durable in the guest journal before the runner sees it (since HOT-51 stage 2 short of a crash of the VM's
  kernel, addendum below) and durable in the runner outbox before the hub sees it.
- PostgreSQL is a host prerequisite of the runner (as for `agent`).

## Addendum (HOT-51 stage 2, 2026-12-02): the guest journal commits without a flush
- The guest journal runs in WAL mode with `synchronous = NORMAL` instead of `FULL`. Every hook decision of every
  session on a VM commits under the journal's one lock; with `FULL` each commit waited for the disk, and under IO
  pressure of the host (incidents of 2026-12-01, HOT-61) for seconds, so decisions missed Claude Code's hook time and
  the guest ended the sessions. The owner's rule: a hook decision must not hang on a log line.
- What changes in the consequence above: a record is durable against a crash of the control process or of the guest
  (the operating system holds the written pages), no longer against a crash of the VM's kernel - then the last commits
  may be lost. Such a VM is replaced (its sessions fail and are started again, ADR-371); a journal whose head fell
  below the runner's cursor is read again from its start (`runner.journal rewound`, 05-runner.md section 6.4).

## Alternatives considered
SQLite on the host (diverges from repository practice, weaker concurrency for the async daemon), PostgreSQL in the guest (boot time, image size).

## Deviation from DESIGN.md
None (DESIGN §8 local PostgreSQL on loopback is followed for the host).
