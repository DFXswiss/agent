-- 20261221135740_merge_operation: the pinned answer of a session's github.merge (ADR-1905)
-- requires: 20261218170000_merge_requests
--
-- `merge_operation`: append-only, one row per accepted `github.merge` of a session: the session's task, the person the
-- request was asked for (the task owner), the pull request, the head and the pull request's link tag the registration
-- named, and the hub's answer - the merge request it asked, or the refusal. A repeated registration answers it from
-- here and never asks again (a grant may have arrived meanwhile); one that names another target is refused.
-- The repository and number are in the clear as in `hub.merge_request`, of a core repository the hub keeps (ADR-1137).

CREATE TABLE hub.merge_operation (
  operation_id  uuid        PRIMARY KEY,
  wg_id         uuid        NOT NULL,
  task_id       uuid        NOT NULL,
  actor_id      uuid        NOT NULL,
  repo          text        NOT NULL CHECK (repo ~ '^[a-z0-9._-]{1,100}/[a-z0-9._-]{1,100}$'),
  number        integer     NOT NULL CHECK (number >= 1),
  head_sha      text        NOT NULL CHECK (head_sha ~ '^[0-9a-f]{40}([0-9a-f]{24})?$'),
  epoch         integer     NOT NULL CHECK (epoch >= 1),
  tag           text        NOT NULL CHECK (length(tag) = 43),
  answer        jsonb       NOT NULL CHECK (jsonb_typeof(answer) = 'object'),
  at            timestamptz NOT NULL
);
CREATE INDEX merge_operation_wg ON hub.merge_operation (wg_id);

REVOKE ALL ON hub.merge_operation FROM PUBLIC;
GRANT SELECT, INSERT ON hub.merge_operation TO {writer};

CREATE TRIGGER merge_operation_no_change BEFORE UPDATE OR DELETE ON hub.merge_operation
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER merge_operation_no_truncate BEFORE TRUNCATE ON hub.merge_operation
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.merge_operation ENABLE ALWAYS TRIGGER merge_operation_no_change;
ALTER TABLE hub.merge_operation ENABLE ALWAYS TRIGGER merge_operation_no_truncate;
