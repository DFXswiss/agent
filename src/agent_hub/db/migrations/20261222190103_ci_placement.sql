-- 20261222190103_ci_placement: ML-20: a CI check the hub placed on any device with room, metadata and sealed parts only
--
-- ML-20 of docs/platform/runner-host-inventory.md (ADR-2020 D-2020-14, ADR-1774 V6): a CI check whose controller's
-- device has no room runs on another eligible device of the pull request's workgroup that has room
-- (`agent_hub.ciplace`). One row per such check:
--
-- - `source_id` the controller's device that asked, `ticket` the digest of the check's key and the run nonce there (one
--   row per run of a check and source: a repeated request of the same run finds its row, a re-run gets a new one);
-- - `session_id` the session that bears the check's VM (D-13), `wg_id` and `epoch` the workgroup key the two parts are
--   sealed under; `cpus` and `memory_mib` the size, `memory_mib` by the class of the device it was placed on (null
--   until it is placed);
-- - `order_sealed`: the check as the controller named it - head, command, owner and the short-lived download link of the
--   head's archive at GitHub - sealed under the workgroup key by the source and opened only by the target device
--   (04-crypto.md section 4.11e); at most 16 KiB, so it can never hold code: the target fetches the head from GitHub
--   itself, and the hub stores no copy of code (ADR-631 addendum of 2026-12-12);
-- - `target_id` the device it runs on (null while it is `requested`), `refused` the devices that refused its VM before
--   it existed (ADR-1774 section 1.4; the hub places it on another device then);
-- - `state` `requested` (stored by the request, not placed yet: the job `ciplace.place` places it, outside the
--   request), `placed` (listed to the target), `running` (the target claimed it, before it obtains the VM), `ended`
--   (the target reported the result, or the controller cancelled it before it started) or `gone` (no device took it,
--   the job could not place the request in time or the switch is off (`unplaced`), or the target was lost: `reason`);
--   `cancel` the controller's reason;
-- - `result_sealed`: the result the target reported, sealed under the same key (state, exit code, times, counts, the
--   log reference, the masked failure tail of a red check, ADR-080); at most 32 KiB.
--
-- A row is kept after the check ended (KONZEPT E-66): the writer has no `DELETE`, no delete of a device or session takes
-- it along (`RESTRICT`), and a change of its target, state or cancel is kept in `hub.row_history`.
-- `ci_placement_target` lists the open placements of a device (its desired state and its occupancy, ADR-1452);
-- `ci_placement_open` the rows the job reads each round: the requests and the placements that have not ended.
--
-- Additive: the previous hub code starts on this schema and never reads the table.

CREATE TABLE hub.ci_placement (
  id uuid PRIMARY KEY,
  source_id uuid NOT NULL REFERENCES hub.device (id) ON DELETE RESTRICT,
  ticket text NOT NULL CHECK (ticket ~ '^[0-9a-f]{32}$'),
  session_id uuid NOT NULL REFERENCES hub.session (id) ON DELETE RESTRICT,
  wg_id uuid NOT NULL,
  epoch integer NOT NULL CHECK (epoch >= 1),
  cpus integer NOT NULL CHECK (cpus BETWEEN 1 AND 64),
  memory_mib integer NULL CHECK (memory_mib BETWEEN 1 AND 1048576),
  order_sealed text NOT NULL CHECK (length(order_sealed) BETWEEN 1 AND 16384),
  target_id uuid NULL REFERENCES hub.device (id) ON DELETE RESTRICT,
  refused uuid[] NOT NULL DEFAULT '{}',
  state text NOT NULL CHECK (state IN ('requested', 'placed', 'running', 'ended', 'gone')),
  reason text NULL CHECK (reason ~ '^[a-z][a-z0-9_]{0,63}$'),
  cancel text NULL CHECK (cancel IN ('superseded', 'closed', 'stopped')),
  result_sealed text NULL CHECK (length(result_sealed) BETWEEN 1 AND 32768),
  created_at timestamptz NOT NULL,
  placed_at timestamptz NULL,
  started_at timestamptz NULL,
  ended_at timestamptz NULL,
  UNIQUE (source_id, ticket),
  CHECK (
    state NOT IN ('placed', 'running')
    OR (target_id IS NOT NULL AND placed_at IS NOT NULL AND memory_mib IS NOT NULL)
  )
);
CREATE INDEX ci_placement_target ON hub.ci_placement (target_id) WHERE state IN ('placed', 'running');
CREATE INDEX ci_placement_open ON hub.ci_placement (created_at, id) WHERE state IN ('requested', 'placed', 'running');
REVOKE ALL ON hub.ci_placement FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.ci_placement TO {writer};

CREATE TRIGGER ci_placement_history AFTER UPDATE ON hub.ci_placement
  FOR EACH ROW WHEN (OLD.target_id IS DISTINCT FROM NEW.target_id OR OLD.state IS DISTINCT FROM NEW.state
    OR OLD.cancel IS DISTINCT FROM NEW.cancel)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'id', '', 'target_id,state,cancel', '');
