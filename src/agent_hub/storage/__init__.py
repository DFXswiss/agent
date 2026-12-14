"""Bounded storage of the hub (HOT-37, ADR-111).

- `contexts`: the retention of the checkpoints of closed tasks (section 1);
- `cleanup`: the cleanup of what is no real data, `agent-hub storage-cleanup` (a dry run unless the owner applies a
  class by name);
- `classes`: the named classes of that cleanup with their reasons; `measure`: its read-only figures (`--measure`);
- `reclaim`: giving the freed space back to the file system, `agent-hub storage-reclaim`;
- `sizes`: the measured size of the database, its tables and its event kinds;
- `counts`: what a pass removed;
- `history`: what the hub keeps of a row it deletes or overwrites (rule E-66).

What a checkpoint holds at all - the transcript and a git reference, never the workspace: the hub stores no copies of
code (rule E-67, ADR-072 addendum 2026-12-12) - is decided by the guest and the runner before it is sealed
(`agent_guest.contexts`, `agent_runner.contexts.gitpart.strip`).
"""
