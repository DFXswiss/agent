-- 20261227113700_session_transition_ready_since: since when a session could take the prompt a step took up
--
-- The hub's alarm names the prompts that waited too long for their delivery and were taken up between two measurements
-- (`agent_hub.scheduler.delivery.delivered`). It judged each step by the session's row as it is now: a session that
-- ended right after was not read at all, and a pause or a resume had overwritten the time its last hold ended
-- (`hub.session.wait_at`), Review 2 of #3212.
--
-- `hub.session_transition.ready_since`: for a step that may have taken a prompt up (`working`, `resuming`), since when
-- the session could have taken it, as the hub knew it at the step; NULL for every other step and for every step stored
-- before this migration, which the alarm leaves out. Additive: no row changes, and the previous hub code runs on this
-- schema.

ALTER TABLE hub.session_transition ADD COLUMN ready_since timestamptz NULL;
