-- Who took part in a pull request (ADR-650, `contexts.involvement`): one row per succeeded operation of this device
-- that touched a pull request, once the hub accepted its registration (`done`), refused it for good (`refused`) or it
-- names no pull request the device can tell (`skipped`: a push to a branch no operation of the device links to a pull
-- request, a merge preparation that found the branch up to date, a second read of the same pull request by the same
-- session); `attempts` (failed registrations), `waits` (waits of a push for the pull request of its branch) and
-- `next_at` hold the backoff while it is `pending`. An operation without a row is due: the operations stored before
-- this migration are registered once as well (the back-fill).
CREATE TABLE runner.context_pr_involvement (
    operation_id uuid PRIMARY KEY,
    state text NOT NULL CHECK (state IN ('pending', 'done', 'refused', 'skipped')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    waits integer NOT NULL DEFAULT 0 CHECK (waits >= 0),
    next_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
