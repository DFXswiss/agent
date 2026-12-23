-- 20261223180000_ci_start: a person's start of the heavy checks of a pull request head as a platform action (docs/platform/pull-request-records.md, "The comments end"; ADR-889)
-- requires: 20261210092540_row_history
--
-- `ci_start` is one start a member with write rights asked for through the Agent API (`agent_hub.cistart`, switch
-- `ci_start_action`): the heavy checks `checks` of exactly `head_sha` of pull request `number` of `repo`, every heavy
-- check of the base's definition when `checks` is empty, as the comment `/agent-ci run <head sha> [<check> ...]` starts
-- them. The hub stores it `open` and answers at once; the CI controller reads the open starts of its organizations
-- (`GET /v1/device/ci-starts`) and ends each once (`POST /v1/device/ci-starts/{start}`): `taken`, after which it starts
-- the checks exactly as for the comment, or `refused` with the reason only the controller can judge (`unknown_check`,
-- `not_the_head`, `not_open`). The end is one conditional update of an open row, so a start is taken at most once, also
-- across restarts of the controller and between two controllers of one organization.
--
-- Clear columns only: IDs, times, the repository, number and head the hub's reader keeps in the clear (ADR-1137), the
-- check names of `.agent/ci.json` and codes of closed lists. Additive: the previous hub code starts on this schema and
-- ignores the table. The hub deletes no row (rule E-66): a start ends, and every update keeps the old values in
-- `hub.row_history`.

CREATE TABLE hub.ci_start (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  repo        text        NOT NULL CHECK (repo ~ '^[a-z0-9-]{{1,39}}/[a-z0-9._-]{{1,100}}$'),
  number      integer     NOT NULL CHECK (number > 0),
  head_sha    text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  -- the named heavy checks, empty for every heavy check of the base's definition
  checks      text[]      NOT NULL CHECK (cardinality(checks) <= 20 AND array_position(checks, NULL) IS NULL
                            AND array_to_string(checks, ' ') ~ '^([a-z0-9][a-z0-9_-]{{0,39}}( [a-z0-9][a-z0-9_-]{{0,39}})*)?$'),
  actor_id    uuid        NOT NULL,
  state       text        NOT NULL CHECK (state IN ('open', 'taken', 'refused')),
  reason      text        CHECK (reason IN ('unknown_check', 'not_the_head', 'not_open')),
  created_at  timestamptz NOT NULL,
  ended_at    timestamptz,
  -- the device whose controller ended it
  device_id   uuid,
  CHECK ((state = 'open') = (ended_at IS NULL)),
  CHECK ((state = 'open') = (device_id IS NULL)),
  CHECK ((state = 'refused') = (reason IS NOT NULL))
);
-- the open starts of an organization, oldest first (the controller's read)
CREATE INDEX ci_start_open ON hub.ci_start (org_id, created_at, id) WHERE state = 'open';
-- the open start of one head (the hub's check for a duplicate)
CREATE INDEX ci_start_open_head ON hub.ci_start (org_id, repo, number, head_sha) WHERE state = 'open';
-- the starts of a pull request of a workgroup, newest first (the person's read)
CREATE INDEX ci_start_pull ON hub.ci_start (wg_id, repo, number, created_at DESC, id DESC);

CREATE TRIGGER ci_start_history AFTER UPDATE OR DELETE ON hub.ci_start
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');

REVOKE ALL ON hub.ci_start FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.ci_start TO {writer};
