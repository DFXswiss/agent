-- 20261223084500_early_stop_event: the cases of the early-stop check the hub decides (pull request #2194)
--
-- A main session works its task through (the owner's order of 2026-12-23). The guest of a main session applies the
-- hub's text rule to the final text of each turn, and the runner carries an early stop - a question in plain text, an
-- announced next step or open work - as the outbox audit `session.stopped_early` (rule, cause, at); the hub decides the
-- case from its own state and continues the session through its notices (`agent_hub.earlystop`), the pattern of the
-- moved-target check (20261221212136_moved_target_event). `early_stop_event` is append-only, one row per step of a case:
--
-- - `found`: the report (`case_id` = `id`): the session, its task, the rule's version, the kind of the early stop
--   (`cause`), the turn's end - the session's `idle` transition of exactly the turn end the report names by its device
--   time (`turn_seq`, its `seq`, and `turn_at`, its `at`): the hub orders turns by `seq` only, and a turn end has one
--   case at most (`early_stop_event_turn`) - and the device whose runner
--   pushed the report (`device_id`): only that runner is known to carry this change, so the continuation is listed to
--   that device alone and needs no runner version;
-- - `final`: the case is not continued, with the reason (`reason`: legitimate, paused, stopped, a newer turn, the
--   session no longer the task's newest main session, a mode or a kind of task that rests by its own rules, `limit` or
--   `no_progress` with the count of continuations, `answers`);
-- - `ordered`: the hub continues the session, with the count of continuations since the last instruction of a person
--   (`answers`);
-- - `delivered`: the device that handed the continuation to the session (`device_id`).
--
-- A case is decided once (`final` or `ordered`) and delivered at most once; the hub deletes nothing (E-66). Never the
-- text: neither the session's final text nor a person's instruction reaches the hub.

CREATE TABLE hub.early_stop_event (
  id          uuid        PRIMARY KEY,
  case_id     uuid        NOT NULL,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  task_id     uuid        NOT NULL,
  session_id  uuid        NOT NULL,
  event       text        NOT NULL CHECK (event IN ('found', 'final', 'ordered', 'delivered')),
  rule        integer     CHECK (rule >= 1),
  cause       text        CHECK (cause IN ('question', 'announced', 'open')),
  turn_at     timestamptz,
  turn_seq    integer     CHECK (turn_seq >= 0),
  reason      text        CHECK (reason ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  answers     integer     CHECK (answers >= 1),
  device_id   uuid,
  at          timestamptz NOT NULL,
  CHECK ((event = 'found') = (case_id = id)),
  CHECK ((event = 'found') = (rule IS NOT NULL AND cause IS NOT NULL AND turn_at IS NOT NULL AND turn_seq IS NOT NULL)),
  CHECK ((event = 'final') = (reason IS NOT NULL)),
  CHECK (event <> 'ordered' OR answers IS NOT NULL),
  CHECK (answers IS NULL OR event IN ('ordered', 'final')),
  CHECK ((event IN ('found', 'delivered')) = (device_id IS NOT NULL))
);
-- one decision and one delivery per case, also against two deciders at once
CREATE UNIQUE INDEX early_stop_event_decided ON hub.early_stop_event (case_id) WHERE event IN ('final', 'ordered');
CREATE UNIQUE INDEX early_stop_event_delivered ON hub.early_stop_event (case_id) WHERE event = 'delivered';
-- one case per turn end of a session: a report sent again (a replay under a new outbox sequence) stores nothing
CREATE UNIQUE INDEX early_stop_event_turn ON hub.early_stop_event (session_id, turn_seq) WHERE event = 'found';
-- the cases the job decides, oldest first, and the session's continuations (the bound and the listing)
CREATE INDEX early_stop_event_found ON hub.early_stop_event (at, id) WHERE event = 'found';
CREATE INDEX early_stop_event_session ON hub.early_stop_event (session_id, at DESC) WHERE event = 'ordered';

REVOKE ALL ON hub.early_stop_event FROM PUBLIC;
GRANT SELECT, INSERT ON hub.early_stop_event TO {writer};

CREATE TRIGGER early_stop_event_no_change BEFORE UPDATE OR DELETE ON hub.early_stop_event
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER early_stop_event_no_truncate BEFORE TRUNCATE ON hub.early_stop_event
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.early_stop_event ENABLE ALWAYS TRIGGER early_stop_event_no_change;
ALTER TABLE hub.early_stop_event ENABLE ALWAYS TRIGGER early_stop_event_no_truncate;
