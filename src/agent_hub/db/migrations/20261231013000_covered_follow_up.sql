-- 20261231013000_covered_follow_up: a reconciliation that still lacks pull requests, and the stored numbers of the repositories outside the figures (ADR-4518)
-- requires: 20261230120622_covered_pulls
--
-- `covered_repo.incomplete_since`: the start of a reading of the repository's open pull requests that GitHub's list
-- answered and that still lacks the first full read of a pull request the hub did not hold; null once a reading is
-- complete (`reconciled_at` moves then). While it is set the repository has no current count, also after a restart of
-- the hub, which forgets what waits (`agent_hub.pulls.covered.reader.Waiting`).
--
-- `covered_cursor`: the row of the job `pulls.covered_repos` per organization gets what the page and the states route
-- say of the repositories outside their figures, worked out by that job and only read by a request (ADR-1191, rule
-- E-101): `unreadable_total` and `pending_total`, the numbers of all of them, and `unreadable` and `pending`, the first
-- ones by name as a list of `{name, reason}`, as many as the contracts of the two routes allow.
--
-- Additive: every column has a default or is nullable, the previous hub code neither reads nor writes them, and it
-- runs on this schema unchanged. No row is deleted and no value is overwritten by the migration (E-66).

ALTER TABLE hub.covered_repo
  ADD COLUMN incomplete_since timestamptz;

ALTER TABLE hub.covered_cursor
  ADD COLUMN unreadable_total integer NOT NULL DEFAULT 0
    CONSTRAINT covered_cursor_unreadable_total CHECK (unreadable_total >= 0),
  ADD COLUMN pending_total integer NOT NULL DEFAULT 0
    CONSTRAINT covered_cursor_pending_total CHECK (pending_total >= 0),
  ADD COLUMN unreadable jsonb NOT NULL DEFAULT '[]'
    CONSTRAINT covered_cursor_unreadable CHECK (jsonb_typeof(unreadable) = 'array'),
  ADD COLUMN pending jsonb NOT NULL DEFAULT '[]'
    CONSTRAINT covered_cursor_pending CHECK (jsonb_typeof(pending) = 'array');
