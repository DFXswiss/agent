-- 20261231160000_covered_told: what a webhook delivery said last of a covered repository and of its pull requests (ADR-4518)
-- requires: 20261231013000_covered_follow_up
--
-- `covered_repo.archive_told_at`: when the hub received the newest `repository` delivery of the actions `archived` or
-- `unarchived` that it took over for the repository (`agent_hub.pulls.covered.delivery`); null while none did. The
-- column `archived` holds what that delivery said, and the list of what the installations reach changes it only with
-- an answer GitHub was asked for after this time (`agent_hub.pulls.covered.repos`), so an older answer never takes the
-- delivery's word back.
--
-- `covered_pull.generation`: how many `pull_request` deliveries wrote the row. A full read of GitHub keeps the number
-- it found when it was asked and writes its answer only while the number is the same (`agent_hub.pulls.covered.store`):
-- GitHub's `updated_at` has the precision of a second, so it does not tell a delivery from an answer of the same
-- second.
--
-- Additive: the one column is nullable and the other has a default, the previous hub code neither reads nor writes
-- them, and it runs on this schema unchanged. No row is deleted and no value is overwritten by the migration (E-66).

ALTER TABLE hub.covered_repo
  ADD COLUMN archive_told_at timestamptz;

ALTER TABLE hub.covered_pull
  ADD COLUMN generation bigint NOT NULL DEFAULT 0
    CONSTRAINT covered_pull_generation CHECK (generation >= 0);
