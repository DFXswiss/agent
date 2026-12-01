"""Bounded storage of the hub (HOT-37, ADR-111).

- `contexts`: the retention of the checkpoints of closed tasks and the sweep of superseded ones (section 1);
- `cleanup`: the one-time cleanup of the stored backlog, `agent-hub storage-cleanup`;
- `reclaim`: giving the freed space back to the file system, `agent-hub storage-reclaim`;
- `sizes`: the measured size of the database, its tables and its event kinds;
- `counts`: what a pass removed.

What a checkpoint holds at all - the transcript, a git reference and only what git does not hold - is decided by the
runner before it seals it (`agent_runner.contexts.gitpart`).
"""
