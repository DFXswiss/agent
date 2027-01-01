-- 20261231233501_ping_hub_id: the hub's ID of a ping this device has with an ID of its own (ADR-4685)
-- The hub does not know which instruction a subagent's turn answered, so the ping it writes for the end of that turn has
-- another ID than the one of this device. The device keeps one ping for the turn (`pings.same_end`): `hub_id` is the
-- hub's ID of it, whose delivery is acknowledged together with the ping's own; it equals `id` for a listed ping this
-- device had no ping of its own for. NULL: the hub listed no ID for it. `via`: how the guest delivered the ping
-- (`hook`, `tool`), for an acknowledgement that follows later; NULL before the delivery and for one of before.
ALTER TABLE runner.ping
    ADD COLUMN hub_id uuid,
    ADD COLUMN via text CHECK (via IN ('hook', 'tool'));
