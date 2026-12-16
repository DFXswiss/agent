-- 20261216021500_auto_merge_class_reason: the hub keeps why a head of a candidate is in no class of its repository while it waits not_eligible (ADR-1276)
-- requires: 20261215194512_auto_merge_read_reasons
--
-- Since ADR-1276 only a head in a class of its repository merges automatically (today `tests`, with the Markdown
-- records of `markdown`), whatever wants the link. A candidate whose head is in no class waits `not_eligible`, and
-- `class_reason` keeps why (`agent_hub.automerge.conditions.class_reason`): `no_class` (the device reported the head in
-- no class), `unread` (a link the hub asked for its class reported none) or `not_asked` (a link set `on` or of a task
-- with the mode, whose class the hub asks no device for). Null for every other row. The check of `reason` is replaced
-- by the list of 20261215194512_auto_merge_read_reasons with `not_eligible` (contracts/enums/auto-merge-reasons.json);
-- no row changes. Additive: the previous hub code starts on this schema and ignores the column, and writes only reasons
-- the wider list holds.

ALTER TABLE hub.auto_merge_state ADD COLUMN class_reason text
  CONSTRAINT auto_merge_state_class_reason CHECK (class_reason IS NULL OR class_reason IN ('unread', 'no_class', 'not_asked'));
ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'not_eligible', 'closed', 'draft', 'fork', 'release_base', 'base_not_allowed',
    'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable', 'changes_requested',
    'pr_text', 'merge_criteria', 'protected_path', 'merge_method', 'approvals', 'named_checks', 'quiet_time',
    'refused', 'outdated', 'stopped'));
