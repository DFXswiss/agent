-- 20261210231117_task_route_origin: keep the oldest verified task.meta of a task as its origin, apart from later edits.
-- The runner reopens this signed, encrypted origin before it runs an explicit task runtime
-- (`agent_runner.sessions.profiles.task_agent_kind`). Rows from before keep no origin: their task runs the default
-- runtime; nothing is copied from the newest stored event, which may be a later edit and not the task's start.
ALTER TABLE runner.profile_event ADD COLUMN origin_author_sig text;
ALTER TABLE runner.profile_event ADD COLUMN origin_sealed jsonb;
ALTER TABLE runner.profile_event ADD COLUMN origin_ts text;
ALTER TABLE runner.profile_event ADD COLUMN origin_event_id uuid;
ALTER TABLE runner.profile_event ADD CONSTRAINT profile_event_origin_all
    CHECK ((origin_author_sig IS NULL) = (origin_sealed IS NULL)
           AND (origin_author_sig IS NULL) = (origin_ts IS NULL)
           AND (origin_author_sig IS NULL) = (origin_event_id IS NULL));
ALTER TABLE runner.profile_event ADD CONSTRAINT profile_event_origin_kind
    CHECK (origin_author_sig IS NULL OR kind = 'task.meta');
