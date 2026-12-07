-- The subscriptions that served a session (ADR-103 section 5): the read of one session and the session rows of a
-- task's consumption sum the rows of `hub.subscription_usage` (`0042_subscription_usage`) of their sessions; without
-- this index each of these reads would scan the whole table.
CREATE INDEX subscription_usage_session ON hub.subscription_usage (session_id);
