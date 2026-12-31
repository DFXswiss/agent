-- 20261230184500_hub_ci_report: The check runs with which the hub's CI controller reports a head (ADR-4550)
-- requires: 20261230133000_hub_ci_controller
-- requires: 20261228095911_core_run_check
--
-- `hub.ci_report`: one row per check run of the App `dfx-agent` the hub's CI controller (`agent_hub.cicontrol.checkruns`)
-- asked GitHub for on a head it checks. `name` is `agent/<check>` or `agent/ci`; `n` counts the check runs of a name on
-- a head, and the newest one says what holds. `check_run_id` is GitHub's ID of it, null while none is known. `phase` and
-- `said` are what it says there, `asked_at` when its creation was sent, `ended_at` when it ended. `failure` (a code,
-- never a text of GitHub) says why a creation gave no ID: a creation is stored before it is sent, with
-- `unclear:sending`, so a hub that stops in between still knows of it and never makes a second one blindly.
--
-- The hub does not delete (E-66): the writer holds no DELETE and an overwritten row is kept by `hub.keep_row()`; a
-- creation that is only sent again keeps no version (bump columns).
--
-- `gh_check_run_ci_open` serves the read of the unfinished check runs of the App under the names of a CI controller, of
-- which there are few, among the entries of the light checks that wait for good.

CREATE TABLE hub.ci_report (
  id            uuid        PRIMARY KEY,
  head_id       uuid        NOT NULL REFERENCES hub.ci_head (id),
  org_id        uuid        NOT NULL,
  name          text        NOT NULL CHECK (name ~ '^agent/[a-z0-9][a-z0-9_-]{{0,39}}$'),
  n             integer     NOT NULL CHECK (n > 0),
  check_run_id  bigint      CHECK (check_run_id > 0),
  phase         text        NOT NULL CHECK (phase IN ('queued', 'in_progress', 'completed')),
  said          text        NOT NULL CHECK (length(said) <= 400),
  asked_at      timestamptz NOT NULL,
  ended_at      timestamptz,
  failure       text        CHECK (failure ~ '^[a-z0-9_:]{{1,64}}$'),
  UNIQUE (head_id, name, n),
  CHECK (ended_at IS NULL OR phase = 'completed')
);
CREATE INDEX ci_report_run ON hub.ci_report (check_run_id) WHERE check_run_id IS NOT NULL;

CREATE INDEX gh_check_run_ci_open ON hub.gh_check_run (app_id, as_of, id)
  WHERE status <> 'completed' AND starts_with(name, 'agent/') AND name <> 'agent/light-checks';

CREATE TRIGGER ci_report_history AFTER UPDATE OR DELETE ON hub.ci_report
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'asked_at,failure');

REVOKE ALL ON hub.ci_report FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.ci_report TO {writer};
