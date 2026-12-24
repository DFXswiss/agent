-- 20261224093003_session_parent_device: the device of a child's parent, kept with the child (ADR-1191, #2046)
--
-- While the hub switch `child_anywhere` is on, a first child that no usable device has room for waits without a
-- device (rule E-92), and the device state of its parent's device lists it (`remote_children`,
-- `agent_hub.operations.remote.listing`) with every other such child of that device's sessions, of all their tasks.
-- The registration bounds that number per device (`agent_hub.operations.placement.device_full`, the hub setting
-- `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING`, Review 2 of #2046 at eb162196, finding 2), which needs the parent's device
-- on the child's own row: `hub.session.parent_device_id`, written once with every child a `subagent.request` creates
-- (`agent_hub.operations.children.create_child`). A session's device is set once and never changed
-- (`agent_hub.sessions.lifecycle.place`, `agent_hub.sessions.child_retry.place`), so the column stays the device the
-- parent runs on for as long as the child waits. It is NULL for a main session, for the hub's next attempt of a refused
-- child (`agent_hub.sessions.child_retry`, which never waits under this bound) and for a child created before this
-- migration that is not waiting now. The partial index on it follows in
-- `20261224093004_session_waiting_parent_device`.
--
-- Back-fill: the first children that wait without a device now (only where the switch has been on) get their parent's
-- device; the statement names them by the predicate of the partial index `session_waiting_first`. This file runs in
-- the migration transaction and requires no migration: the hub applies the files outside a transaction, among them
-- `20261223212858_session_waiting_first`, after that transaction, so the back-fill does not rely on that index and
-- may read `hub.session` once. The hub is stopped while it migrates (runbooks/platform-release.md steps 4 and 5), so
-- no request waits for these statements; the previous hub code neither writes nor reads the new column.

ALTER TABLE hub.session ADD COLUMN parent_device_id uuid;
UPDATE hub.session c SET parent_device_id = p.device_id FROM hub.session p
  WHERE p.id = c.parent_session_id AND c.device_id IS NULL AND c.state = 'requested'
  AND c.parent_session_id IS NOT NULL AND c.retry_of IS NULL;
