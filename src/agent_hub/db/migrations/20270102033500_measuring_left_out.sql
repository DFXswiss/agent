-- 20270102033500_measuring_left_out: the rows the pull request of a measuring run does not hold (ADR-2852)
-- requires: 20270101113000_measuring_standstill_repairs
--
-- The hub writes a result into develop's lists only when the line fits there, so a run may have a sound result its pull
-- request does not hold. `left_out` names these rows by their list, of every run of the pull request, as the commit was
-- written last: `{"test-results": ["a run"]}`. The renewal between the nights then measures such a row again and does not
-- wait for a merge that would not renew it.
--
-- Additive: the column is null for the runs there are, and null says nothing is known. The previous hub code neither
-- reads nor writes it. What it leaves behind while that code writes a commit anew at most measures a row once more.

ALTER TABLE hub.measuring_run ADD COLUMN left_out jsonb NULL;
