-- 20270102113000_login_refusal_attempts: How often, when and for which stored login the platform logged a record in by itself (ADR-1882, "Built: the need of every login")
-- requires: 20261228005000_login_refusal_times
--
-- A restart of the daemon forgot how many own logins of a record failed in a row, that one had worked whose token the
-- usage endpoint had not taken yet, and which login of the record an attempt was for, so a record removed and stored
-- again under its ID inherited the end of the tries of the one before it.
-- `failed_at`: when the failed own login ended; with a `retry_at` in the year 3000 the time the platform gave up. A row
-- says so from the start of a login on, until an outcome that permits another one is written.
-- `login_failures`: the own logins that failed in a row, one that is under way counted as failed until it ends. NULL:
-- the row is from before this migration.
-- `worked_version`: the version the last own login started for when it worked, until the endpoint takes its token.
-- `login_ts`: the signed time of the sealed record of `failed_version` or `worked_version`, whichever is there. One
-- before the start of the record's generation (`runner.subscription_generation.began`) is of a former login.
-- `login_hash`: the SHA-256 hash of the tokens that record held, so another login is told from another name of the same
-- one. No token can be read from it.
-- Additive, no rewrite of the table.
ALTER TABLE runner.login_refusal
    ADD COLUMN failed_at timestamptz,
    ADD COLUMN login_failures integer CHECK (login_failures >= 0),
    ADD COLUMN worked_version integer CHECK (worked_version > 0),
    ADD COLUMN login_ts text,
    ADD COLUMN login_hash text;
