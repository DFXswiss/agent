# ADR-022: Runner and guest local stores

Status: Accepted (2026-11-21)
Corrected by [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (2026-12-22, rule [E-96](../KONZEPT.md#e-96)): the runner's own PostgreSQL cluster on the macOS of a runner device is today's state that ADR-2020 removes (D-2020-3, D-2020-4), never the target.

- [KONZEPT](../KONZEPT.md): §6
- Deviates from DESIGN.md: no

## Context
KONZEPT §6: all relevant events are stored immediately and locally on the execution device.
The `agent` repository uses a local PostgreSQL cluster (`agent_cli.pg`: loopback only, own port, trust auth, identity file outside the DB).
Spike B's guest used SQLite.
The VM boot path must stay small (ADR-009).

## Decision
- **Runner host**: own PostgreSQL cluster under `$AGENT_RUNNER_HOME/pg` (default `~/.local/share/agent-runner`), managed with the `agent_cli.pg` pattern, schema `runner` (`02-data-model.md` §4).
  Device identity in `device.json` + `keys/device.key` (0600), outside the database.
  Scope keys at rest encrypted with a storage key derived from the device seed.
- **Guest**: SQLite journal `/var/lib/agent-guest/journal.db` (owner root control process, 0600), stdlib only; records pruned 24 h after runner acknowledgement.
- Never shares data directories, ports or launchd labels with an existing `agent` installation.

## Consequences
- An event is durable in the guest journal before the runner sees it (since HOT-51 stage 2 short of a crash of the VM's
  kernel, addendum below) and durable in the runner outbox before the hub sees it.
- PostgreSQL is a host prerequisite of the runner (as for `agent`).

## Addendum (2026-12-02, HOT-51 stage 2): the guest journal commits without a flush
Decision of the implementation (not of the owner), taken on 2026-12-02.
- The guest journal runs in WAL mode with `synchronous = NORMAL` instead of `FULL`.
  Every hook decision of every
  session on a VM commits under the journal's one lock; with `FULL` each commit waited for the disk, and under IO
  pressure of the host (incidents of 2026-12-01, HOT-61) for seconds, so decisions missed Claude Code's hook time and
  the guest ended the sessions.
  The rule given for HOT-51: a hook decision must not hang on a log line.
- Reason: only what was not yet on the disk when the VM's kernel crashed can be lost.
  In exactly that case the VM is
  gone anyway: it is replaced and its sessions start again (by themselves since release 44, ADR-371).
  In return no hook
  decision hangs on the disk any more.
- What changes in the consequence above: a record is durable against a crash of the control process or of the guest
  (the operating system holds the written pages), no longer against a crash of the VM's kernel - then the commits since
  the last checkpoint (at most about 5 s) may be lost.
- So that a VM started again on its own disk after such a crash never makes the runner skip records: on every new boot
  (`/proc/sys/kernel/random/boot_id` differs from the one stored in `guest_meta`) the journal's record numbers continue
  `BOOT_GAP` (1,000,000) higher, beyond any cursor the runner can hold; the runner tolerates gaps.
  A journal whose head
  fell below the runner's cursor is read again from its start (the reader raises `guest_journal_rewound`,
  `agent_runner/sessions/consume.py` logs `runner.journal rewound` and reads the new journal from its start).
- No checkpoint runs inside a commit (`wal_autocheckpoint = 0`): the control process copies the WAL every 5 s on a
  connection of its own (`control_routes/journal_checkpoint.py`, a passive checkpoint that waits for no writer), so
  the flush a checkpoint needs never holds up a decision.
  `NORMAL` concerns only the journal database (with its
  tables of sessions, prompt registry, pending calls and pings, which stay consistent with one another); the
  workspace, checkpoints and exports are files the guest writes outside it.
- Independent of this: a decision hook answers within 8 s, with the closed answer (`deny` or `block`) when no decision
  is there (ADR-064 §2 as amended).

## Addendum (2026-12-04): the runner store needs a password for every login
Decision of the implementation (not of the owner), taken on 2026-12-04.
- The runner host's cluster no longer follows the `agent_cli.pg` pattern in its authentication (Context above: trust
  auth).
  It accepts exactly one login: the role `agent` with the cluster's own random password over 127.0.0.1
  (`scram-sha-256`, `pg_hba.conf` holds that one rule).
  The password lives in `pg/pgpass` (libpq's password file,
  0600, in the 0700 `pg/`), written through to the drive before the cluster depends on it; the DSN names the file
  (and `password=''`, so a `PGPASSWORD` of the environment does not replace it).
- A new cluster is created that way; a cluster of an older runner (trust) is changed at its next start, keeping its
  data.
  The runner doctor's check `postgresql` fails (`store_auth`) unless the running store asks for the password
  at a login of the role without it.
- Everything else of the pattern stays: 127.0.0.1 only, own port file, `pg_ctl` lifecycle.
  The legacy clusters of
  `agent_cli` are unchanged (ADR-001).
  Details: `05-runner.md` §1.4, `agent_runner/store/cluster.py`.

## Alternatives considered
SQLite on the host (diverges from repository practice, weaker concurrency for the async daemon), PostgreSQL in the guest (boot time, image size).

## Deviation from DESIGN.md
None (DESIGN §8 local PostgreSQL on loopback is followed for the host).
