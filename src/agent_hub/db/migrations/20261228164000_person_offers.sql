-- 20261228164000_person_offers: what a person may do on GitHub, worked out outside the request and stored as the pages show it
-- requires: 20261228123000_person_acts
-- requires: 20261214110324_core_pulls
-- requires: 20261219165955_deploy_mailbox
--
-- agent.dfx.swiss shows only what lies in the hub's database exactly as shown (KONZEPT E-101). The jobs of
-- `agent_hub.personacts` work out what the pages of ADR-3726 show and store it here; the requests only select it.
--
-- - `person_act.state`: the state of an act as shown; its outcome may now be `act_unanswered`, set by the job
--   `personacts.settle` when the time of the request ended without one. The same job sets the state of a row the
--   previous hub code ended, which writes the outcome alone.
-- - `github_right.expired_at`: when the right became too old to be shown; null while it counts.
-- - `core_pull_acts`: one row per pull request of a core repository, written when its answer changed: `acts` lists each
--   act with its `conditions` and its `refusals`, one per kind of person (the role GitHub gives the account, also as the
--   author, or why no right is known), `author_id` is the GitHub account of the author, and `head_sha` the head it was
--   worked out for: an answer for another head is not shown.
-- - `release_own`: the same for a release pull request of DFXswiss/agent and a workgroup with a live deploy target.
--
-- Every write to GitHub is still judged from the tables themselves in its own transaction. No history for the two new
-- tables: every value is derived from tables that keep their own. Additive: the previous hub code reads none of it.

ALTER TABLE hub.person_act ADD COLUMN state text NOT NULL DEFAULT 'waiting'
  CHECK (state IN ('waiting', 'done', 'failed'));
ALTER TABLE hub.person_act DROP CONSTRAINT person_act_outcome_check;
ALTER TABLE hub.person_act ADD CONSTRAINT person_act_outcome_check
  CHECK (outcome IN ('done', 'act_not_connected', 'act_no_access', 'act_refused', 'act_stale', 'act_invalid',
    'act_unclear', 'act_unanswered'));
UPDATE hub.person_act SET state = CASE WHEN outcome = 'done' THEN 'done' ELSE 'failed' END WHERE outcome IS NOT NULL;
CREATE INDEX person_act_waiting ON hub.person_act (created_at) WHERE state = 'waiting';

ALTER TABLE hub.github_right ADD COLUMN expired_at timestamptz;

CREATE TABLE hub.core_pull_acts (
  pull_id    uuid        PRIMARY KEY REFERENCES hub.core_pull (id),
  org_id     uuid        NOT NULL,
  state      text        NOT NULL,
  head_sha   text        NOT NULL,
  author_id  bigint,
  acts       jsonb       NOT NULL,
  changed_at timestamptz NOT NULL
);
CREATE INDEX core_pull_acts_open ON hub.core_pull_acts (pull_id) WHERE state = 'open';

CREATE TABLE hub.release_own (
  wg_id      uuid        NOT NULL,
  number     integer     NOT NULL CHECK (number > 0),
  org_id     uuid        NOT NULL,
  offer      jsonb       NOT NULL,
  changed_at timestamptz NOT NULL,
  PRIMARY KEY (wg_id, number)
);

REVOKE ALL ON hub.core_pull_acts, hub.release_own FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_acts, hub.release_own TO {writer};
