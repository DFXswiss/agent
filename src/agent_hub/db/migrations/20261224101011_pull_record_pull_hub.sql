-- 20261224101011_pull_record_pull_hub: the hub's own read of the pull requests outside the core repositories and its Ready of them (docs/platform/pull-request-records.md, "The hub acts outside the core repositories")
-- requires: 20261224090004_pull_record_pull_head
--
-- Behind the switch `pull_records_outside_hub` of `src/agent_hub/features.json` (with `pull_records` and
-- `pull_records_all_repositories`), the hub reads the open pull requests of `hub.pull_record_pull` in the repositories
-- its existing installation reaches itself (`agent_hub.records.outside_read`, in the pass of the reader `pulls.read`)
-- and marks one ready that a session asked for and the hub accepted (`agent_hub.records.outside_write`). While the switch
-- is off nothing writes or reads the new columns; every existing row keeps them NULL.
--
-- - `state`: the state GitHub named at the hub's last read (`open`, `closed`, `merged`); NULL before the first read;
--   `out_of_scope` when the hub does not read the repository (outside its installation, or listed), which the read
--   takes again only at a new head.
-- - `facts`: what that read found of the pull request, as one JSON object (`outside_read.facts_of`): its node ID, the
--   head GitHub names, whether it is a draft, the state of the checks of that head, whether GitHub can merge it,
--   whether the trusted `.github/pr-guard.json` of the default branch lets the A38 guard set Ready, and a person's draft
--   hold (`automerge.rules.draft_hold.ready_hold`). NULL before the first read and after a read that did not answer.
-- - `read_at`: the time of that read; a change of it alone keeps no version of the row.
-- - `ready_head`, `ready_operation`, `ready_actor`, `ready_at`: the Ready check H3e accepted for a session (its head, its
--   operation, the GitHub account it acts as, the time); all three of head, operation and time or none
--   (`pull_record_pull_ready`).
-- - `ready_outcome`: what the hub's writer made of it (`claimed` while it writes, then `done`, `reverted`,
--   `revert_failed`, `refused:<code>` or `failed`; `stale` or `expired` without a write); NULL while it waits.
--
-- Two partial indexes keep the jobs' reads of one bounded range: `pull_record_pull_due` the rows to read of one
-- organization, the oldest read first, and `pull_record_pull_ready_due` the Readies that wait for the writer. Nothing is
-- deleted; the history trigger is recreated so a change of `read_at` alone keeps no version either.

ALTER TABLE hub.pull_record_pull
  ADD COLUMN state text NULL CONSTRAINT pull_record_pull_state CHECK (state IN ('open', 'closed', 'merged', 'out_of_scope')),
  ADD COLUMN facts jsonb NULL CONSTRAINT pull_record_pull_facts CHECK (jsonb_typeof(facts) = 'object'),
  ADD COLUMN read_at timestamptz NULL,
  ADD COLUMN ready_head text NULL CONSTRAINT pull_record_pull_ready_head
    CHECK (ready_head ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ADD COLUMN ready_operation uuid NULL,
  ADD COLUMN ready_actor bigint NULL CONSTRAINT pull_record_pull_ready_actor CHECK (ready_actor > 0),
  ADD COLUMN ready_at timestamptz NULL,
  ADD COLUMN ready_outcome text NULL CONSTRAINT pull_record_pull_ready_outcome
    CHECK (ready_outcome ~ '^[a-z][a-z0-9_:]{{0,63}}$'),
  ADD CONSTRAINT pull_record_pull_ready CHECK (num_nonnulls(ready_head, ready_operation, ready_at) IN (0, 3));

CREATE INDEX pull_record_pull_due ON hub.pull_record_pull (org_id, read_at NULLS FIRST, id)
  WHERE state IS NULL OR state = 'open' OR head_at > read_at;
CREATE INDEX pull_record_pull_ready_due ON hub.pull_record_pull (ready_at, id)
  WHERE ready_head IS NOT NULL AND ready_outcome IS NULL;

DROP TRIGGER pull_record_pull_history ON hub.pull_record_pull;
CREATE TRIGGER pull_record_pull_history AFTER UPDATE OR DELETE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'updated_at,read_at');
