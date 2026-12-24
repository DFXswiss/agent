-- 20261224111500_pull_record_pull_light: the hub's own start of the light checks of the pull requests outside the core repositories (docs/platform/pull-request-records.md, "The hub acts outside the core repositories")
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
--
-- One partial index keeps the job's read of one bounded range: `pull_record_pull_light_due` the starts that wait.
-- The partial index `pull_record_pull_due` of the reader's read is made anew without the rows whose read found them
-- outside the installation's reach (`facts` `{"unreached": true}`, `agent_hub.records.outside_read.UNREACHED`) until
-- a new head, so such a row is no longer read every minute; the index holds no data of its own.
-- Nothing is deleted, and the history trigger stays as it is.

ALTER TABLE hub.pull_record_pull
  ADD COLUMN light_head text NULL CONSTRAINT pull_record_pull_light_head
    CHECK (light_head ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ADD COLUMN light_at timestamptz NULL,
  ADD COLUMN light_outcome text NULL CONSTRAINT pull_record_pull_light_outcome
    CHECK (light_outcome ~ '^[a-z][a-z0-9_:]{{0,63}}$'),
  ADD CONSTRAINT pull_record_pull_light CHECK (num_nonnulls(light_head, light_at) IN (0, 2));

CREATE INDEX pull_record_pull_light_due ON hub.pull_record_pull (light_at, id)
  WHERE light_head IS NOT NULL AND light_outcome IS NULL;

DROP INDEX hub.pull_record_pull_due;
CREATE INDEX pull_record_pull_due ON hub.pull_record_pull (org_id, read_at NULLS FIRST, id)
  WHERE head_at > read_at OR ((state IS NULL OR state = 'open') AND (facts IS NULL OR NOT facts ? 'unreached'));
