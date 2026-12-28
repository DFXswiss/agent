-- 20261228005000_login_refusal_times: When a login was renewed after a 401, and the failed own login of a record version with its next try (ADR-1882, "Built: the need of every login")
-- requires: 20261227214605_login_refusal
--
-- `renewed_at`: when the renewal after a `401` was made. Its mark holds as long as the one of a refusal, 24 h, so a
-- login first read again later (another device measured it meanwhile) gets a renewal of its own. NULL beside a
-- `renewed_version`: noted by a release that does not know the column, in a row without a time; that mark has no limit.
-- After a rollback such a release changes `renewed_version` alone, so a `renewed_at` noted before stays beside the new
-- version: its mark ends earlier then, at worst with one renewal more.
-- `failed_version`, `failed_blocker` and `retry_at`: the version the platform's last own login failed for, what stopped
-- it (`human_check`, `login_failed`, `mailbox_missing`) and when it may be tried again. A restart of the daemon forgot
-- them and started the login again within that time. They go with a login that worked and with a reading with windows of
-- a newer version. The file of the table says that a row goes with the next reading with windows: only the marks up to
-- the version that was read go, and the row once it holds none (02-data-model.md, `login_refusal`).
-- Additive, no rewrite of the table: a release before this one ignores the columns.
ALTER TABLE runner.login_refusal
    ADD COLUMN renewed_at timestamptz,
    ADD COLUMN failed_version integer CHECK (failed_version > 0),
    ADD COLUMN failed_blocker text CHECK (char_length(failed_blocker) BETWEEN 1 AND 40),
    ADD COLUMN retry_at timestamptz,
    ADD CONSTRAINT login_refusal_failed_whole CHECK (
        (failed_version IS NULL) = (failed_blocker IS NULL) AND (failed_version IS NULL) = (retry_at IS NULL)
    );
