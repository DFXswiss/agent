-- The skill source settings of the device's organizations (ADR-433 section 1; 02-data-model.md section 4).
-- `skill_settings`: the newest verified `settings.skills` event per organization and `ref` (the organization itself:
-- its source; a workgroup: that workgroup's override), "newest" by the hub's scope order, kept as received with the
-- author's verified signing key and opened only into memory when a session starts.
CREATE TABLE runner.skill_settings (
    org_id uuid NOT NULL,
    target_id uuid NOT NULL,
    event_id uuid NOT NULL,
    scope_seq bigint NOT NULL CHECK (scope_seq > 0),
    author_sig text NOT NULL,
    sealed jsonb NOT NULL,
    PRIMARY KEY (org_id, target_id)
);

-- An older runner had no consumer of `settings.skills` and moved its cursor past such events (only the cursor moves for
-- an event without a consumer). The organization scopes are pulled once more from their start, so the consumer
-- `skills.settings` keeps every setting written before this runner; their few kinds (profiles, org whiteboards, device
-- profiles, skill settings) are kept idempotently, like every repeat after a crash (`inbox.dispatch`).
UPDATE runner.inbox_cursor SET scope_seq = 0 WHERE scope_id IN (SELECT org_id FROM runner.log_head);
