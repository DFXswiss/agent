-- 20261217203000_core_pull_orders: the hub's orders for open pull requests no session works on (ADR-1517)
-- requires: 20261214110324_core_pulls
--
-- An open pull request of a core repository whose responsible task has no working session and no person-wait gets
-- an order of the hub (`agent_hub.openpulls`): a notice to the task's newest main session whose turn has ended
-- (`notice`), or a new main session of the task, reopened when it was closed (`start`); the device hands the notice of
-- the order as a prompt of the platform (`agent_hub.notices.pull`). One order per pull request, head, kind and
-- session at most, so the hub never wakes a task in a loop; `gave_up` records once per pull request and head that a
-- started session ended without a new head.
--
-- The hub does not delete (E-66): the grants hold no DELETE, and an overwritten row (its `delivered_at`) is copied by
-- `hub.keep_row()`. `repo_id` references `hub.core_repo`, as every table of the core pull requests (ADR-1137) does;
-- organization, task and session IDs are plain IDs without a foreign key.

CREATE TABLE hub.core_pull_order (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  number        integer     NOT NULL CHECK (number > 0),
  head_sha      text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  task_id       uuid        NOT NULL,
  kind          text        NOT NULL CHECK (kind IN ('notice', 'start', 'gave_up')),
  -- the session the notice goes to: the task's newest main session (`notice`) or the one the hub started (`start`)
  session_id    uuid,
  ordered_at    timestamptz NOT NULL,
  delivered_at  timestamptz,
  delivered_by  uuid,
  CHECK ((kind = 'gave_up') = (session_id IS NULL)),
  CHECK ((delivered_at IS NULL) = (delivered_by IS NULL)),
  CHECK (kind <> 'gave_up' OR delivered_at IS NULL)
);

-- at most one order of a kind per pull request, head and session (one `gave_up` per pull request and head)
CREATE UNIQUE INDEX core_pull_order_once ON hub.core_pull_order
  (repo_id, number, head_sha, kind, coalesce(session_id, '00000000-0000-0000-0000-000000000000'::uuid));
-- the open notices of a session (`agent_hub.notices.pull.listed`)
CREATE INDEX core_pull_order_open ON hub.core_pull_order (session_id, ordered_at) WHERE delivered_at IS NULL;

REVOKE ALL ON hub.core_pull_order FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_order TO {writer};

CREATE TRIGGER core_pull_order_history AFTER UPDATE OR DELETE ON hub.core_pull_order
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
