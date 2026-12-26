# Pull request #31: Unpair a device

- Draft against `develop`, head `080ce3df86b182d513385faa31494a006d536666`, checks green.
- Written by your subagent `019a0c15-1000-7000-8000-000000000015` (profile `development`), which still runs and waits for its next instruction.

## Review 1 at `080ce3df86b182d513385faa31494a006d536666`

Outcome: rejected, one merge blocker (regression).

`hub/locks.py:17`: `unpair` takes the audit lock before the pairing lock, `pair` takes them the other way round.
Two calls at the same moment wait for each other for good, and pairing, which works today, stands still with them.
