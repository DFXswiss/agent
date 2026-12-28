-- 20261228190500_workflow_run_outside: a re-run in a repository the hub does not coordinate but its installation reaches (ADR-3800)
-- requires: 20261226100904_workflow_run_request
--
-- `outside` marks a re-run an admin of the organization asked for in a repository outside the list the hub coordinates
-- (`agent_hub.workflowruns.outside`). The hub may never have seen that run, so its workflow, branch, commit and attempt
-- are NULL where the mirror of the deliveries holds none; GitHub judges the run. Such a request is a re-run alone, of no
-- pull request and without the heavy slot. Every other request keeps what the table demanded of it before.
--
-- Additive: the previous hub code names no `outside`, so it writes false and meets the old demands. A request marked
-- true that it finds queued it ends `refused` `rights_lost`, since it knows no repository outside the list; it sends
-- nothing. `workflow_run_request_check1` is the check that a run and its attempt come together; the third one below holds
-- it for every request that is not outside.

ALTER TABLE hub.workflow_run_request
  ADD COLUMN outside boolean NOT NULL DEFAULT false,
  ALTER COLUMN workflow DROP NOT NULL,
  ALTER COLUMN branch DROP NOT NULL,
  ALTER COLUMN head_sha DROP NOT NULL,
  DROP CONSTRAINT workflow_run_request_check1,
  ADD CONSTRAINT workflow_run_request_attempt CHECK (run_attempt IS NULL OR run_id IS NOT NULL),
  ADD CONSTRAINT workflow_run_request_outside CHECK (NOT outside OR (action = 'rerun' AND number IS NULL AND NOT heavy)),
  ADD CONSTRAINT workflow_run_request_kept CHECK (outside OR (workflow IS NOT NULL AND branch IS NOT NULL
    AND head_sha IS NOT NULL AND (run_id IS NULL) = (run_attempt IS NULL)));
