-- The pull-request links of a session (spec 16 section 18.6): `contexts.store.own_session` and
-- `outbox.handlers_metrics.session_of_workvm` ask on every log chunk and work VM metric sample whether the session
-- registered a link in `hub.pr_link` (`0019_session_context`); without this index each of these reads would scan the
-- whole table.
CREATE INDEX pr_link_session ON hub.pr_link (session_id);
