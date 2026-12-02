-- Preserve the first verified task.meta independently of later title edits. The runner reopens this signed,
-- encrypted origin before selecting a billable runtime; existing task.meta rows become their legacy origin.
ALTER TABLE runner.profile_event ADD COLUMN origin_author_sig text;
ALTER TABLE runner.profile_event ADD COLUMN origin_sealed jsonb;
UPDATE runner.profile_event SET origin_author_sig = author_sig, origin_sealed = sealed WHERE kind = 'task.meta';
ALTER TABLE runner.profile_event ADD CONSTRAINT profile_event_origin_pair
    CHECK ((origin_author_sig IS NULL) = (origin_sealed IS NULL));
ALTER TABLE runner.profile_event ADD CONSTRAINT profile_event_origin_kind
    CHECK (origin_author_sig IS NULL OR kind = 'task.meta');
