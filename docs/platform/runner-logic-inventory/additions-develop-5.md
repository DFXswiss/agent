# Runner logic inventory: additions for device code develop changed up to 57c8c4a

Every hunk of the diff 20cb08e..57c8c4a of the device packages (`src/agent_runner`, `src/agent_guest`; `src/agent_cli` is unchanged) was read:
four files of one pull request. #855 (ADR-855) lets `github.merge` refuse a merge whose migrations would take a number the base took meanwhile, take one twice, leave a gap or change a base migration (DY-01), and lets the executor merge one pull request at a time per repository and base under a lock of its own store with a bounded wait (DY-02);
the nested `merge.decide` only calls the existing merge gate (GA-47).
Line numbers refer to 57c8c4a.

## Modules

`src/agent_runner/github/merge.py` | DY-01, DY-02, GA-47
`src/agent_runner/github/migration_note.py` | DY-01
`src/agent_runner/github/migration_numbers.py` | DY-01

## Items

### DY-01  The device refuses a merge by the migration rule of the base
- where: `src/agent_runner/github/merge.py` `migration_refusal` (592), `_assessed` (580), `_declares` (572), `merge_check` (621, 637), `merge` (666, 703), `MIGRATION_READS` (490, 614-616), `_own_permissions` (723, 740); `src/agent_runner/github/migration_note.py` `merge_refusal` (157), `_renumbered` (50) (in `keeper_migrations.py` until ADR-1316 P9a);
  `src/agent_runner/github/migration_numbers.py` `requirements_only` (787, called at 783), `REPAIR_TEXT` (117)
- names: `agent_runner.github.merge:migration_refusal`, `agent_runner.github.merge:_assessed`, `agent_runner.github.merge:_declares`, `agent_runner.github.migration_note:merge_refusal`, `agent_runner.github.migration_note:_renumbered`, `agent_runner.github.merge:MIGRATION_READS`, `agent_runner.github.merge:_own_permissions`
- kind: policy-check, admit, choose
- decides: that `github.merge`, in the pre-check and again right before the merge call, refuses `merge_outdated` with the number to take when the pull request's new or changed migrations, read against the current tip of the base, take a number the base took meanwhile, take one twice, leave a gap or change a base migration; that a base without a declaration that fits checks nothing;
  that a rename which keeps the file's bytes and belongs to a repair the review decides (`REPAIR_TEXT`), or in an ID series changes only its `-- requires:` lines, does not block the merge, although the status `agent/migrations` stays red for it;
  that for a declaring base the merge's App token is widened to `pull_requests: read` (`MIGRATION_READS`) and the reading scope emptied around the merge call (`_own_permissions`); and what the refusal says.
- inputs: the base's `.agent/migrations.json`, the series directories at the tip, the pull request's files, the released lists, read with the executor's GitHub client.
- hub knows today: the refusal of the operation; the status `agent/migrations` of the CI (MQ-14) applies the same rule elsewhere.
- two devices differ: devices on different releases apply different versions of the rule, so one refuses a merge another lets through; the read of the tip happens on each device at its own moment.
- verdict: moves
- why: a merge gate rule (GA-47): the central executor that makes the merge call (ADR-538 P4) checks the migrations once, with one version of the rule, and the hub sends the refusal; no device judges a merge.
- adr538: P4
- risk: medium

### DY-02  The device serialises merges onto a base by a lock of its own store, with its own wait bound
- where: `src/agent_runner/github/merge.py` `serialised` (529), `lock_key` (509), `LOCK_WAIT_S` (497), `LOCK_POLL_S` (499), `BUSY` (500), `RETARGETED` (85), `merge` (666-703)
- names: `agent_runner.github.merge:serialised`, `agent_runner.github.merge:lock_key`, `agent_runner.github.merge:LOCK_WAIT_S`, `agent_runner.github.merge:RETARGETED`
- kind: schedule, threshold, local-state
- decides: that on a base that declares migration series this device merges one pull request at a time per repository and base, under an in-process lock and an advisory lock of its own store; that a merge waits at most 120 s for the one before it and then fails `timeout`, retryable; and that a base that changed while the merge waited is refused `merge_outdated`.
  Since ADR-1905 and WP-29a (RG-04) no device merges: `serialised` and `lock_key` have no production caller left and stay only for the parity copy `tests/platform/hub/automerge/rules/device_original.py`.
- inputs: the device's store, the daemon's event loop, the pull request's base.
- hub knows today: the operation and its outcome; not which merges wait for each other.
- two devices differ: the lock exists only in one device's store, so two devices (or two executors with separate stores) merge onto the same base at once and both pass the migration check against the same tip (ADR-855 section 1 says so).
- verdict: moves
- why: the order of merges onto one base is a decision for all devices together: the hub, or the one central executor of ADR-538 P4, serialises them per base and hands one merge at a time; a lock per device cannot keep two devices apart.
- adr538: P4
- risk: medium

## Existing items the range extends

- GA-47 (moves, WP-29): `agent_runner.github.merge:merge.decide` (680) is the nested call of the merge gate `_decide` inside `merge`, read once the lock of DY-02 is held.
- `agent_runner.github.merge:LOCK_POLL_S` (499), the poll interval of the advisory lock, is a mechanic of waiting for the store (`transport`).
