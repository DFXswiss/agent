-- 20261224114757_release_canary: the canary task of a release request on one named runner device (ADR-1821 section 13)
-- requires: 20261219170459_release_approvals
-- requires: 20261224111851_device_release_pause
--
-- `release_canary` binds one ordinary task to one release request: the task the approving person created with it
-- (`person_id`). It waits without a device (`waiting`) until the operator command `agent-hub release canary` names the
-- device and the release commit (`device_id`, `commit_sha`, `bound_at`); the scheduler places it only there
-- (`agent_hub.scheduler.canary`). It ends `passed`, `failed` or, without having run, `ended`, the last two with a
-- `reason`. `stopped_at`: the rollout opened a device again before it ran.
--
-- The head of the canary branch as the hub's background job last read it at GitHub: `seen_sha` (NULL with a `read_at`:
-- no such branch), `seen_parents`, `seen_signature` (GitHub's state of its signature) and `read_at`, when that read
-- began; `read_error` and `error_at` of a read that failed since. The command and the result use these columns alone
-- (rule E-93). `base_sha` is the head kept at the binding, `head_sha` the commit the canary made.
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the table.

CREATE TABLE hub.release_canary (
  task_id         uuid        PRIMARY KEY,
  release_id      uuid        NOT NULL UNIQUE REFERENCES hub.release_request (id),
  org_id          uuid        NOT NULL,
  wg_id           uuid        NOT NULL,
  person_id       uuid        NOT NULL,
  state           text        NOT NULL CHECK (state IN ('waiting', 'passed', 'failed', 'ended')),
  reason          text        CHECK (reason ~ '^[a-z_]{{1,40}}$'),
  device_id       uuid,
  commit_sha      text        CHECK (commit_sha ~ '^[0-9a-f]{{40}}$'),
  bound_at        timestamptz,
  base_sha        text        CHECK (base_sha ~ '^[0-9a-f]{{40}}$'),
  head_sha        text        CHECK (head_sha ~ '^[0-9a-f]{{40}}$'),
  seen_sha        text        CHECK (seen_sha ~ '^[0-9a-f]{{40}}$'),
  seen_parents    text[]      CHECK (cardinality(seen_parents) <= 3),
  seen_signature  text        CHECK (seen_signature ~ '^[A-Z_]{{1,40}}$'),
  read_at         timestamptz,
  read_error      text        CHECK (read_error ~ '^[a-z0-9_]{{1,64}}$'),
  error_at        timestamptz,
  stopped_at      timestamptz,
  created_at      timestamptz NOT NULL,
  updated_at      timestamptz NOT NULL,
  CHECK ((device_id IS NULL) = (commit_sha IS NULL) AND (device_id IS NULL) = (bound_at IS NULL)),
  CHECK ((state IN ('failed', 'ended')) = (reason IS NOT NULL)),
  CHECK ((state = 'passed') = (head_sha IS NOT NULL)),
  CHECK (base_sha IS NULL OR device_id IS NOT NULL),
  CHECK ((seen_sha IS NULL) = (seen_parents IS NULL) AND (seen_sha IS NULL) = (seen_signature IS NULL)),
  CHECK (seen_sha IS NULL OR read_at IS NOT NULL),
  CHECK ((read_error IS NULL) = (error_at IS NULL))
);
-- the canaries the job `release.facts` looks at every pass (`agent_hub.release.canary`)
CREATE INDEX release_canary_waiting ON hub.release_canary (created_at, task_id) WHERE state = 'waiting';

-- a read that finds the same head moves only its time, which alone keeps nothing
CREATE TRIGGER release_canary_history AFTER UPDATE OR DELETE ON hub.release_canary
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'task_id', '', '', '', 'read_at,error_at');

REVOKE ALL ON hub.release_canary FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.release_canary TO {writer};
