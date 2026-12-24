-- 20261224114757_release_canary: the canary task of a release request on one named runner device (ADR-1821 section 11)
-- requires: 20261219170459_release_approvals
-- requires: 20261224111851_device_release_pause
--
-- `release_canary` binds one ordinary task to one release request: the task the approving person created with it
-- (`person_id`). It waits without a device (`waiting`) until the operator command `agent-hub release canary` names the
-- device and the release commit (`device_id`, `commit_sha`, `bound_at`); the scheduler places it only there
-- (`agent_hub.scheduler.canary`). `base_sha` is the head of the canary branch before it ran, read in the background
-- (`base_read_at`; NULL sha: no such branch), `head_sha` the commit it made. It ends `passed`, `failed` or, without
-- having run, `ended`, the last two with a `reason`. `stopped_at`: the rollout opened a device again before it ran.
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the table.

CREATE TABLE hub.release_canary (
  task_id       uuid        PRIMARY KEY,
  release_id    uuid        NOT NULL UNIQUE REFERENCES hub.release_request (id),
  org_id        uuid        NOT NULL,
  wg_id         uuid        NOT NULL,
  person_id     uuid        NOT NULL,
  state         text        NOT NULL CHECK (state IN ('waiting', 'passed', 'failed', 'ended')),
  reason        text        CHECK (reason ~ '^[a-z_]{{1,40}}$'),
  device_id     uuid,
  commit_sha    text        CHECK (commit_sha ~ '^[0-9a-f]{{40}}$'),
  bound_at      timestamptz,
  base_sha      text        CHECK (base_sha ~ '^[0-9a-f]{{40}}$'),
  base_read_at  timestamptz,
  head_sha      text        CHECK (head_sha ~ '^[0-9a-f]{{40}}$'),
  stopped_at    timestamptz,
  created_at    timestamptz NOT NULL,
  updated_at    timestamptz NOT NULL,
  CHECK ((device_id IS NULL) = (commit_sha IS NULL) AND (device_id IS NULL) = (bound_at IS NULL)),
  CHECK ((state IN ('failed', 'ended')) = (reason IS NOT NULL)),
  CHECK ((state = 'passed') = (head_sha IS NOT NULL)),
  CHECK (base_sha IS NULL OR base_read_at IS NOT NULL)
);
-- the canaries the job `release.facts` looks at every pass (`agent_hub.release.canary.settle`)
CREATE INDEX release_canary_waiting ON hub.release_canary (created_at, task_id) WHERE state = 'waiting';

CREATE TRIGGER release_canary_history AFTER UPDATE OR DELETE ON hub.release_canary
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'task_id', '', '', '');

REVOKE ALL ON hub.release_canary FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.release_canary TO {writer};
