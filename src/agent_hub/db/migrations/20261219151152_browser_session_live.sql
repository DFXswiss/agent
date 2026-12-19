-- 20261219151152_browser_session_live: the valid browser sessions of a user found by one index range
-- requires: 0001_hub
--
-- `GET /v1/orgs/{{org}}/access` (`agent_hub.orgs.access`) reads the browser sessions of a page of members that are not
-- ended and not expired. The hub never deletes a session (E-66), so the index `browser_session_user` of 0001 holds
-- every session a user ever had and the read would grow with the history of each account. This partial index holds
-- only the sessions that were never ended, ordered by their expiry: the read takes the range after now for each user
-- and touches no ended session and no expired one. Nothing else changes.

CREATE INDEX browser_session_live ON hub.browser_session (user_id, expires_at) WHERE ended_at IS NULL;
