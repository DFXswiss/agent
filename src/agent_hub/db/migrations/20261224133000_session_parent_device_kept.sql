-- 20261224133000_session_parent_device_kept: the device of every child's parent on the child's row, kept by triggers, for the remote children of the device state (ADR-1191)
-- requires: 20261224093003_session_parent_device
--
-- `remote_children` of `GET /v1/device/state` (`agent_hub.operations.remote.LISTING_SQL`) lists the children of a
-- device's sessions that run on another device and have not ended or ended within the last hour. The parent's device
-- is on the parent's row, so no index of the child could start at the device: the read joined every session the device
-- ever ran (35.7 ms at 300,000 ended ones), or read every running and recent child of the hub (about 26 ms at 4,000;
-- V1 of docs/platform/hub-call-inventory/V1.md). A child can outlive its parent by more than an hour, so the parent's
-- liveness is no filter.
--
-- `20261224093003_session_parent_device` (#2046) added `hub.session.parent_device_id` and the hub writes it with every
-- child a `subagent.request` creates (`agent_hub.operations.children.create_child`); it leaves it NULL for the hub's
-- next attempt of a refused child (`agent_hub.sessions.child_retry`) and for a child created before it that was not
-- waiting. The listing must find every child its parent's device has elsewhere, the attempts included, so two triggers
-- keep the column equal to the parent's `device_id` on every child, whoever writes the row:
-- `session_parent_device` (BEFORE INSERT or UPDATE OF `parent_session_id`, `parent_device_id`) reads it from the
-- parent's row - for a child of `create_child` the same value the hub wrote -, and `session_children_device` (AFTER
-- UPDATE OF `device_id`, when it changed) writes the new device into the parent's children, through `session_parent`
-- (a parent placed after its children were written). Neither column is one the history trigger `session_history`
-- keeps, so the copy writes no history row. The partial index of #2046 (`session_waiting_parent_device`) holds only
-- first children (`retry_of` NULL) that wait without a device, so the attempts this writes are not in it.
--
-- The fill below runs in the migration transaction (the hub is stopped while it migrates, runbooks/platform-release.md
-- steps 4 and 5), so it writes only the children the listing can still return: those without an end and those that
-- ended within the listing's window (`agent_hub.operations.remote.RECENT`, one hour), with one more hour for a clock of
-- the hub behind the database's. A child that ended before keeps its value: it is outside the window for good. At
-- 308,102 sessions with 104,051 children the fill wrote 4,070 rows in 118 and 180 ms; the fill of every child took
-- 2,337 and 2,781 ms (1 CPU, 2 GiB, PostgreSQL 16, 2026-12-21; 02-data-model.md).

CREATE FUNCTION hub.session_parent_device() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.parent_session_id IS NULL THEN
    NEW.parent_device_id := NULL;
  ELSE
    NEW.parent_device_id := (SELECT p.device_id FROM hub.session p WHERE p.id = NEW.parent_session_id);
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.session_parent_device() FROM PUBLIC;
CREATE TRIGGER session_parent_device BEFORE INSERT OR UPDATE OF parent_session_id, parent_device_id ON hub.session
  FOR EACH ROW EXECUTE FUNCTION hub.session_parent_device();

CREATE FUNCTION hub.session_children_device() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  UPDATE hub.session SET parent_device_id = NEW.device_id
  WHERE parent_session_id = NEW.id AND parent_device_id IS DISTINCT FROM NEW.device_id;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.session_children_device() FROM PUBLIC;
CREATE TRIGGER session_children_device AFTER UPDATE OF device_id ON hub.session
  FOR EACH ROW WHEN (OLD.device_id IS DISTINCT FROM NEW.device_id) EXECUTE FUNCTION hub.session_children_device();

UPDATE hub.session c SET parent_device_id = p.device_id FROM hub.session p
WHERE p.id = c.parent_session_id AND p.device_id IS NOT NULL
  AND c.parent_device_id IS DISTINCT FROM p.device_id
  AND (c.ended_at IS NULL OR c.ended_at > now() - interval '2 hours');
