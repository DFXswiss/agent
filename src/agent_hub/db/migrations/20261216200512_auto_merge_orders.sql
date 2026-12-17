-- 20261216200512_auto_merge_orders: the merge orders of a person, set centrally on the hub and carried out by the hub's auto-merge (ADR-1433)
-- requires: 20261216021500_auto_merge_class_reason
--
-- Owner's words of 2026-12-16: "das ist eigentlich etwas das zentral auf dem agent hub gesetzt und vom agent hub
-- durchgeführt werden sollte, der claude session selbst sollte es nicht zustehen zu mergen, eigentlich ist das agent
-- hub arbeit".
--
-- `auto_merge_order` is one merge order of a workgroup: merge every pull request of the tasks of `person_id` in the
-- repository `repo` (lower case, `owner/name`) into `base` - never a release branch - that was opened before `until`
-- (null: no end). An admin of the organization sets it (`set_by`, `set_at`) and ends it (`ended_by`, `ended_at`); a
-- session never does (`agent_hub.automerge.orders`). The hub decides every covered pull request on the mechanical
-- conditions of auto-merge alone, without a class (`agent_hub.automerge.conditions`, owner's words of 2026-12-16 "der
-- hub hat keine inteligenz, der kann nicht die art von einem pr erkennen").
--
-- The hub deletes no row (rule E-66): an order is ended, never removed, and every update keeps the old values in
-- `hub.row_history`. Additive: the previous hub code starts on this schema and ignores the table.

CREATE TABLE hub.auto_merge_order (
  id         uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  wg_id      uuid        NOT NULL,
  person_id  uuid        NOT NULL,
  repo       text        NOT NULL CHECK (repo = lower(repo) AND repo ~ '^[a-z0-9][a-z0-9-]{{0,38}}/[a-z0-9._-]{{1,100}}$'),
  base       text        NOT NULL CHECK (octet_length(base) BETWEEN 1 AND 255 AND lower(base) NOT IN ('staging', 'main')),
  until      timestamptz,
  set_by     uuid        NOT NULL,
  set_at     timestamptz NOT NULL,
  ended_by   uuid,
  ended_at   timestamptz,
  CHECK ((ended_by IS NULL) = (ended_at IS NULL))
);
CREATE INDEX auto_merge_order_wg ON hub.auto_merge_order (wg_id, set_at DESC, id DESC);
CREATE INDEX auto_merge_order_open ON hub.auto_merge_order (wg_id, person_id, repo) WHERE ended_at IS NULL;

CREATE TRIGGER auto_merge_order_history AFTER UPDATE OR DELETE ON hub.auto_merge_order
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');

REVOKE ALL ON hub.auto_merge_order FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.auto_merge_order TO {writer};
