-- 20261221212136_moved_target_event: the cases of the moved-target check the hub decides (ADR-1316 P9b, decision D-5)
--
-- A moved target branch is never a reason to wait (ADR-497). Since P9b the guest of a main session applies the hub's
-- text rule to the final text of each turn, and the runner carries a match as the outbox audit
-- `session.target_moved {rule, at}`; the hub decides the case from its own state and answers through its notices
-- (`agent_hub.movedtarget`). `moved_target_event` is append-only, one row per step of a case:
--
-- - `found`: the report (`case_id` = `id`): the session, its task, the rule's version and the turn's end - the session's
--   `idle` or `suspended` transition the hub held when the report came (`turn_seq`, its `seq`, and `turn_at`, its `at`):
--   the hub orders turns by `seq` only, never by a guest's or device's clock;
-- - `final`: the case needs no answer, with the reason (`reason`: legitimate, no pull request in the hub's state, a
--   conflict, finished, a newer turn, the session no longer the task's newest main session, `exhausted` after
--   `answers` answers in a row);
-- - `ordered`: the hub answers it, with the rows of the pull requests the answer names (`heads`, `[{id}]` of
--   `hub.core_pull`, ADR-1137) and the count of answers in a row (`answers`);
-- - `delivered`: the device that handed the answer to the session (`device_id`).
--
-- A case is decided once (`final` or `ordered`) and delivered at most once; the hub deletes nothing (E-66).

CREATE TABLE hub.moved_target_event (
  id          uuid        PRIMARY KEY,
  case_id     uuid        NOT NULL,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  task_id     uuid        NOT NULL,
  session_id  uuid        NOT NULL,
  event       text        NOT NULL CHECK (event IN ('found', 'final', 'ordered', 'delivered')),
  rule        integer     CHECK (rule >= 1),
  turn_at     timestamptz,
  turn_seq    integer     CHECK (turn_seq >= 0),
  reason      text        CHECK (reason ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  answers     integer     CHECK (answers >= 1),
  heads       jsonb       CHECK (jsonb_typeof(heads) = 'array'),
  device_id   uuid,
  at          timestamptz NOT NULL,
  CHECK ((event = 'found') = (case_id = id)),
  CHECK ((event = 'found') = (rule IS NOT NULL AND turn_at IS NOT NULL AND turn_seq IS NOT NULL)),
  CHECK ((event = 'final') = (reason IS NOT NULL)),
  CHECK ((event = 'ordered') = (heads IS NOT NULL)),
  CHECK (answers IS NULL OR event IN ('ordered', 'final')),
  CHECK ((event = 'delivered') = (device_id IS NOT NULL))
);
-- one decision and one delivery per case, also against two deciders at once
CREATE UNIQUE INDEX moved_target_event_decided ON hub.moved_target_event (case_id) WHERE event IN ('final', 'ordered');
CREATE UNIQUE INDEX moved_target_event_delivered ON hub.moved_target_event (case_id) WHERE event = 'delivered';
-- the cases the job decides, oldest first, and the session's earlier counted decisions (answers in a row): its answers
-- and the cases past the bound, which carry the count on
CREATE INDEX moved_target_event_found ON hub.moved_target_event (at, id) WHERE event = 'found';
CREATE INDEX moved_target_event_session ON hub.moved_target_event (session_id, at DESC)
  WHERE event = 'ordered' OR (event = 'final' AND reason = 'exhausted');

REVOKE ALL ON hub.moved_target_event FROM PUBLIC;
GRANT SELECT, INSERT ON hub.moved_target_event TO {writer};

CREATE TRIGGER moved_target_event_no_change BEFORE UPDATE OR DELETE ON hub.moved_target_event
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER moved_target_event_no_truncate BEFORE TRUNCATE ON hub.moved_target_event
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.moved_target_event ENABLE ALWAYS TRIGGER moved_target_event_no_change;
ALTER TABLE hub.moved_target_event ENABLE ALWAYS TRIGGER moved_target_event_no_truncate;
