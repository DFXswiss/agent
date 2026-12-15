-- 20261215135430_auto_merge_attempt_unclear: An auto-merge attempt settled outdated after a merge call without a clear answer carries the code upstream_error
-- requires: 20261211125621_auto_merge_attempt
--
-- ADR-695 addendum of 2026-12-15 point 3 (`github.automerge.outcome_of`): a merge call whose answer was lost or out of
-- form, after which GitHub reports no merge of the ordered head, is settled `outdated` with the code `upstream_error`,
-- which the hub counts against the head like a refusal (three stop the link). `code` was allowed only with `refused`
-- (`auto_merge_attempt_check1`); it is now allowed with `refused`, and with `outdated` as `upstream_error` only. The
-- previous runner code writes no such row and runs on this schema unchanged.
--
-- `head_key` is the opaque head key (`head_key` of the facts) of the head the hub ordered the attempt for, written when
-- the device begins it: a row without an outcome (the daemon stopped in its merge call, or the call's answer was lost)
-- is settled `merged` only by a merge of exactly that head, also when the order names the attempt only by its ID. Null
-- for a row written before this column and for an attempt the device never began (`outdated`); such a row is never
-- settled `merged`.
ALTER TABLE runner.auto_merge_attempt ADD COLUMN head_key text
  CHECK (length(head_key) = 43 AND head_key ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$');
ALTER TABLE runner.auto_merge_attempt DROP CONSTRAINT auto_merge_attempt_check1;
ALTER TABLE runner.auto_merge_attempt ADD CONSTRAINT auto_merge_attempt_code
    CHECK (code IS NULL OR outcome = 'refused' OR (outcome = 'outdated' AND code = 'upstream_error'));
