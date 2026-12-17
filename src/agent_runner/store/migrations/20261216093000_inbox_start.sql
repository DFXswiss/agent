-- 20261216093000_inbox_start: the position a device began a workgroup scope at (ADR-538 section 6a)
--
-- A device that gets a workgroup scope for the first time loads no history: it loads the latest state of the scope
-- (`inbox.pull.BEGIN_KINDS`) up to the scope's present position and sets its cursor there (`inbox.pull.Inbox._begin`).
-- This row keeps that position: an event at or below it that a session start or a read names (a routed prompt, the
-- params of a child, the result of an original operation, the chat of a task) is fetched from the hub on demand
-- (`inbox.pull.Inbox.fetch`, `queries.refetch`). No row: the device pulled the scope from its start (every scope of a
-- device in operation before this migration), and nothing is fetched.
CREATE TABLE runner.inbox_start (
    scope_id uuid PRIMARY KEY,
    start_seq bigint NOT NULL CHECK (start_seq >= 0),
    begun_at timestamptz NOT NULL DEFAULT now()
);
