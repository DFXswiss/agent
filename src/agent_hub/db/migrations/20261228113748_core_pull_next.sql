-- 20261228113748_core_pull_next: what happens next on each open pull request, worked out outside the request and stored as the page shows it
-- requires: 20261214110324_core_pulls
--
-- agent.dfx.swiss shows only what lies in the hub's database exactly as shown, worked out before the page asks (KONZEPT
-- E-101). The next step of an open pull request (ADR-3368) follows from the coordinator's state, sessions, operations,
-- checks and merge requests, so the job `coordinator.next_steps` works it out every few seconds
-- (`agent_hub.coordinator.nextstore`) and stores it here; the list of every open pull request
-- (`GET /v1/orgs/{{org}}/pulls/open-all`) reads the row and works out nothing.
--
-- One row per pull request, written when its answer changed:
-- - `wgs`: the workgroups whose data `work` names - the one of its task and the one of its merge request.
-- - `work`: the field `work` of that list for a caller who reads all of them.
-- - `outside`: the same field for every other caller, `hidden` unless the merge lies with the owner.
-- - `changed_at`: when the hub worked out this answer first.
--
-- A pull request that is no longer open keeps its last row. No history: every value is derived from tables that keep
-- their own. IDs, times, fixed words and flags only.

CREATE TABLE hub.core_pull_next (
  pull_id    uuid        PRIMARY KEY REFERENCES hub.core_pull (id),
  org_id     uuid        NOT NULL,
  wgs        uuid[]      NOT NULL,
  work       jsonb       NOT NULL,
  outside    jsonb       NOT NULL,
  changed_at timestamptz NOT NULL
);

REVOKE ALL ON hub.core_pull_next FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_next TO {writer};
