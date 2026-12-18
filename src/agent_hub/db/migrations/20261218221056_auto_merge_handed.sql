-- 20261218221056_auto_merge_handed: auto-merge keeps the attempt it handed to the hub's merge executor with the link's state (ADR-1660 section 3)
-- requires: 20261216185925_auto_merge_declared_classes
--
-- While the hub hands auto-merge's attempts to its merge executor (ADR-1660 section 3, `merging.policy.hands_over`),
-- a link's open attempt is carried out by the executor, never by the device. `handed` keeps the ID of the attempt the
-- hub handed over (`agent_hub.automerge.store._hand_over`), so the device report reads it with the link's state and
-- needs no statement of its own (ADR-1191, `POST /v1/device/pr-watch`); the link is handed while `handed` equals its
-- open `attempt`. Null for every row before; additive: the previous hub code starts on this schema and ignores it.

ALTER TABLE hub.auto_merge_state ADD COLUMN handed uuid;
