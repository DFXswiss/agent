-- 20261224121328_pull_record_pull_merge: the hub's merge of the pull requests outside the core repositories through its one merge executor (docs/platform/pull-request-records.md, "The hub acts outside the core repositories")
-- requires: 20261224111500_pull_record_pull_light
--
-- Behind the switch `pull_records_outside_hub` of `src/agent_hub/features.json` (with `pull_records` and
-- `pull_records_all_repositories`), the reader builds the facts of auto-merge of a pull request outside the core
-- repositories with the builder of the core repositories (`agent_hub.records.outside_merge.build_due`,
-- `agent_hub.automerge.hubfacts.build`), and the job `records.outside_merge` asks the one merge executor for its merge
-- (`agent_hub.merging.requests.enqueue_automatic`, origin `records_outside`). While the switch is off nothing writes or
-- reads the new columns; every existing row keeps them NULL.
--
-- - `merge_head`, `merge_base`, `merge_facts`: the head, the base and the facts of the last build; `merge_failure` why
--   the last build kept none (a code); `merge_built_at` its time.
-- - `merge_asked`: the head the job last asked the executor to merge, so it asks once per head.
--
-- Two partial indexes keep the reads of one bounded range: `pull_record_pull_merge_due` the open, ready, green and
-- mergeable rows the reader may build, and `pull_record_pull_merge_ready` the rows with a build.
-- The history trigger is made anew so a change of the build alone keeps no version, as `hub.core_pull_facts` keeps
-- none; indexes hold no data of their own.
-- The origin `records_outside` joins the origins of `hub.merge_request`; nothing is deleted.

ALTER TABLE hub.pull_record_pull
  ADD COLUMN merge_head text NULL CONSTRAINT pull_record_pull_merge_head
    CHECK (merge_head ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ADD COLUMN merge_base text NULL CONSTRAINT pull_record_pull_merge_base
    CHECK (char_length(merge_base) BETWEEN 1 AND 255),
  ADD COLUMN merge_facts jsonb NULL CONSTRAINT pull_record_pull_merge_facts
    CHECK (jsonb_typeof(merge_facts) = 'object'),
  ADD COLUMN merge_failure text NULL CONSTRAINT pull_record_pull_merge_failure
    CHECK (merge_failure ~ '^[a-z][a-z0-9_:]{{0,63}}$'),
  ADD COLUMN merge_built_at timestamptz NULL,
  ADD COLUMN merge_asked text NULL CONSTRAINT pull_record_pull_merge_asked
    CHECK (merge_asked ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ADD CONSTRAINT pull_record_pull_merge CHECK (num_nonnulls(merge_head, merge_base, merge_facts) IN (0, 3));

CREATE INDEX pull_record_pull_merge_due ON hub.pull_record_pull (org_id, updated_at, id)
  WHERE state = 'open' AND (facts ->> 'draft') = 'false' AND (facts ->> 'checks') = 'success'
    AND (facts ->> 'mergeable') = 'clean';
CREATE INDEX pull_record_pull_merge_ready ON hub.pull_record_pull (merge_built_at, id)
  WHERE merge_head IS NOT NULL AND merge_failure IS NULL AND state = 'open';

DROP TRIGGER pull_record_pull_history ON hub.pull_record_pull;
CREATE TRIGGER pull_record_pull_history AFTER UPDATE OR DELETE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'updated_at,read_at,read_due_at,merge_head,merge_base,merge_facts,merge_failure,merge_built_at,merge_asked');

ALTER TABLE hub.merge_request DROP CONSTRAINT merge_request_origin_check;
ALTER TABLE hub.merge_request ADD CONSTRAINT merge_request_origin_check
  CHECK (origin IN ('api', 'auto_merge', 'merge_order', 'coordinator', 'release', 'records_outside'));
