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
