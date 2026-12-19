-- 20261219013056_ui_health_slot: up to 8 concurrent UI health reports add to separate counter rows, so none of them waits for another's commit (ADR-1191, M50)
-- requires: 20261210092540_row_history
--
-- `POST /v1/telemetry/ui` added every report to the one row of `hub.ui_health_daily` per day, version and view
-- (`0030_ui_health`). Reports of the same views at once each waited for the row locks of every report before them
-- until that report's commit had flushed its WAL: eight clients at once took 169 to 215 ms per report in the timing
-- job of develop e326b1f2 (run 50420114762, part 13/20), and a single upsert 235.9 ms on a work VM whose disk delays
-- each write by 5 ms (violation of ADR-1191, entry M50 of `docs/platform/hub-call-inventory.md`).
--
-- `hub.ui_health_slot` holds the same counters in `SLOTS` (8) rows per day, version and view, told apart by `slot`.
-- A report adds to the rows of the first slot whose transaction-scoped advisory lock it gets without waiting
-- (`pg_try_advisory_xact_lock(0x75695F73, slot)`, `agent_hub.telemetry.store.UPSERT`), so up to 8 reports at once
-- never touch the same row; with all 8 taken it adds to the slot of its backend's process ID and waits for the
-- reports that hold that slot's rows until their commits, as every report did before. Eight keep the read of 90
-- days within its bound when every slot of every day holds counters (16 took up to 69.7 ms on the work VM of the
-- figures, too close to the bound for the slower runners of CI). The read sums the slots and the rows of
-- `hub.ui_health_daily` (`store.rows`), so the counters and their answers stay the same; no row is moved or changed.
--
-- The counters are kept like those of `hub.ui_health_daily` (rule E-66): the trigger `ui_health_slot_kept` turns a
-- delete into nothing (`hub.keep_in_place`, `20261210092540_row_history`).
--
-- Every change is additive: the previous hub code starts on this schema, keeps adding to `hub.ui_health_daily` and
-- never reads the new table.

CREATE TABLE hub.ui_health_slot (
  day        date     NOT NULL,
  version    text     NOT NULL CHECK (version ~ '^[0-9A-Za-z][0-9A-Za-z.+_-]{{0,63}}$'),
  view       text     NOT NULL CHECK (view ~ '^[a-z]+(-[a-z]+)*(\.[a-z]+(-[a-z]+)*)?$' AND length(view) <= 64),
  slot       smallint NOT NULL CHECK (slot >= 0 AND slot < 8),
  reports    bigint   NOT NULL CHECK (reports >= 1),
  blocks     bigint   NOT NULL CHECK (blocks >= 0),
  blocked_ms bigint   NOT NULL CHECK (blocked_ms >= 0),
  max_bucket smallint NOT NULL CHECK (max_bucket >= 0),
  PRIMARY KEY (day, version, view, slot)
);

REVOKE ALL ON hub.ui_health_slot FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.ui_health_slot TO {writer};

CREATE TRIGGER ui_health_slot_kept BEFORE DELETE ON hub.ui_health_slot
  FOR EACH ROW EXECUTE FUNCTION hub.keep_in_place();
