-- 20261224090000_ci_start_record: the start of the light checks a Review 1 record queues for a pull request outside the core repositories (docs/platform/pull-request-records.md, "Light checks, Ready and the prompts outside the core repositories")
-- requires: 20261223180000_ci_start
-- requires: 20261223213000_pull_record_pull
--
-- A start of `hub.ci_start` has an origin. `person` is the start of `20261223180000_ci_start`: a member asked for it,
-- `actor_id` names the member and the CI controller of a device of the workgroup takes it. `record` is new: while
-- `pull_records` and `pull_records_all_repositories` are on, the hub stores it `open` in the transaction of a Review 1
-- record without merge blocker of a pull request outside the core repositories (`agent_hub.operations.review_records`,
-- `agent_hub.cistart.records`). It names the task of the pull request's row of `hub.pull_record_pull` in `task_id`,
-- the `review.verdict` operation that registered the record in `operation_id` and its device in `for_device`, no
-- member and no check names: the light checks are those the repository's trusted `.github/pr-guard.json` names in
-- `lifecycle.light_workflows`, which only the device reads. That device takes it (`GET /v1/device/light-starts`,
-- `POST /v1/device/light-starts/{start}`) and dispatches the workflows with the account of that operation, which it
-- keeps; the CI controller never reads a start of origin `record` (its reads join `hub.core_pull`, and name
-- the origin). The device ends it `taken`, or `refused` with the one reason only it can judge: `no_light_workflows`
-- (the trusted file names none), `not_dispatchable` (a fork's head, another base than `develop` or a long-lived head
-- branch, `agent_runner.ci.light.refusal`) or `workflow_changed` (the branch changed or added a listed workflow, so its
-- own file would run with the repository's secrets). A start whose head is no longer the head of the row reads
-- `not_the_head`, one no device ended within an hour `expired`: derived when read, never written, as for a person's.
--
-- Clear columns only, as before. Additive: the previous hub code starts on this schema, writes `origin` `person` by its
-- default and never reads a start of origin `record` (every read of `agent_hub.cistart.store` joins `hub.core_pull`).
-- The hub deletes no row (rule E-66); the history trigger of the table keeps every update.

ALTER TABLE hub.ci_start
  ADD COLUMN origin text NOT NULL DEFAULT 'person' CONSTRAINT ci_start_origin CHECK (origin IN ('person', 'record')),
  ADD COLUMN task_id uuid NULL REFERENCES hub.task (id),
  ADD COLUMN operation_id uuid NULL,
  ADD COLUMN for_device uuid NULL,
  ALTER COLUMN actor_id DROP NOT NULL,
  ADD CONSTRAINT ci_start_origin_actor CHECK ((origin = 'person') = (actor_id IS NOT NULL)),
  ADD CONSTRAINT ci_start_origin_task CHECK ((origin = 'record') = (task_id IS NOT NULL)),
  ADD CONSTRAINT ci_start_origin_operation CHECK ((origin = 'record') = (operation_id IS NOT NULL)),
  ADD CONSTRAINT ci_start_origin_device CHECK ((origin = 'record') = (for_device IS NOT NULL)),
  ADD CONSTRAINT ci_start_record_checks CHECK (origin = 'person' OR cardinality(checks) = 0);

-- the reasons of a refusal: the controller's of a person's start, the device's of a start of a record
ALTER TABLE hub.ci_start DROP CONSTRAINT ci_start_reason_check;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_reason_check
  CHECK (reason IN ('unknown_check', 'no_light_workflows', 'not_dispatchable', 'workflow_changed'));
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_reason_origin CHECK (
  reason IS NULL OR (origin = 'person') = (reason = 'unknown_check')
);

-- the open starts of a record the device is to take, oldest first (the device's read and end)
CREATE INDEX ci_start_open_device ON hub.ci_start (for_device, created_at, id)
  WHERE state = 'open' AND origin = 'record';
