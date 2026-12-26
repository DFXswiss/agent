-- 20261225021500_inbox_begin: how far a begin of a workgroup scope came that did not end yet (ADR-538 section 6a)
--
-- A device that gets a workgroup scope for the first time loads the state events of the scope up to its present
-- position (`inbox.pull.Inbox._begin`). This row is written in the transaction that hands such an event to its
-- consumers, so a begin that is interrupted or longer than one pull goes on behind the last event it handled, never
-- from the start of the scope. It is deleted in the transaction that sets the scope's cursor (`runner.inbox_cursor`):
-- a scope with a cursor has no row here. No row and no cursor: the begin starts at 0.
CREATE TABLE runner.inbox_begin (
    scope_id uuid PRIMARY KEY,
    scope_seq bigint NOT NULL CHECK (scope_seq > 0)
);
