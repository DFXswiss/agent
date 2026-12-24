-- 20261224111500_pull_record_pull_light: the hub's own start of the light checks of the pull requests outside the core repositories, and the budget of its read (docs/platform/pull-request-records.md, "The hub acts outside the core repositories")
-- requires: 20261224101011_pull_record_pull_hub
--
-- Behind the switch `pull_records_outside_hub` of `src/agent_hub/features.json` (with `pull_records` and
-- `pull_records_all_repositories`), a Review 1 record without a merge blocker at the row's head marks the row
-- (`agent_hub.records.outside_light.MARK`), and the job `records.outside_light` dispatches the light workflows the
-- trusted `.github/pr-guard.json` names on the head branch. While the switch is off nothing writes or reads the new
-- columns; every existing row keeps them NULL.
--
-- - `light_head`, `light_at`: the head whose clean Review 1 record asked for the start, and the time; both or none
--   (`pull_record_pull_light`).
-- - `light_outcome`: what the job made of it (`claimed` while it dispatches, then `done`, `refused:<code>` or
--   `failed`; `stale`, `expired`, `no_branch`, `no_light_workflows` or `platform_ci` without a dispatch); NULL while it
--   waits.
-- - `read_due_at`: the time the hub's last read named for the next one (`agent_hub.records.outside_read`, "The read
--   budget"): a minute while the row is busy, else half an hour; NULL until the first read.
--
-- One partial index keeps the job's read of one bounded range: `pull_record_pull_light_due` the starts that wait.
-- The partial index `pull_record_pull_due` of the reader's read is made anew on `read_due_at`, and
-- `pull_record_pull_changed` holds the rows that changed after their last read (`updated_at` or `head_at` after
-- `read_at`), so the read takes two bounded ranges instead of every open row each minute. `pull_record_pull_compare`
-- holds the Readies GitHub answered without their head once a later read named facts (`ready_outcome` `compare`,
-- `outside_write`).
-- The history trigger is made anew so a change of `read_due_at` alone keeps no version either; indexes hold no data of
-- their own, and nothing is deleted.

ALTER TABLE hub.pull_record_pull
  ADD COLUMN light_head text NULL CONSTRAINT pull_record_pull_light_head
    CHECK (light_head ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ADD COLUMN light_at timestamptz NULL,
  ADD COLUMN light_outcome text NULL CONSTRAINT pull_record_pull_light_outcome
    CHECK (light_outcome ~ '^[a-z][a-z0-9_:]{{0,63}}$'),
  ADD COLUMN read_due_at timestamptz NULL,
  ADD CONSTRAINT pull_record_pull_light CHECK (num_nonnulls(light_head, light_at) IN (0, 2));

CREATE INDEX pull_record_pull_light_due ON hub.pull_record_pull (light_at, id)
  WHERE light_head IS NOT NULL AND light_outcome IS NULL;

DROP INDEX hub.pull_record_pull_due;
CREATE INDEX pull_record_pull_due ON hub.pull_record_pull (org_id, read_due_at NULLS FIRST, id)
  WHERE state IS NULL OR state = 'open';
CREATE INDEX pull_record_pull_changed ON hub.pull_record_pull (org_id, read_at, id)
  WHERE updated_at > read_at OR head_at > read_at;
CREATE INDEX pull_record_pull_compare ON hub.pull_record_pull (ready_at, id)
  WHERE ready_outcome = 'compare';

DROP TRIGGER pull_record_pull_history ON hub.pull_record_pull;
CREATE TRIGGER pull_record_pull_history AFTER UPDATE OR DELETE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'updated_at,read_at,read_due_at');
