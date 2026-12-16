-- 20261215151501_subagent_retry: The failure reason of a session and the chain of a subagent's attempts
-- requires: 0079_remote_children
--
-- `runner.session.failure_reason` and `failure_detail`: the closed failure reason of a session that ended `failed`
-- (`sessions.events.fail`) and, for a start refused for capacity, the refused resource (`details.capacity`, e.g.
-- `disk`); NULL for every other session. The parent's device reads them for `get_subagent_result` of a refused child
-- (`subagents.retries`).
-- `runner.remote_child.retry_of`: for a child the hub created as the next attempt of a subagent a device refused for
-- lack of capacity (`remote_children[].retry_of`), the first child of the chain - the session ID its parent holds;
-- NULL for every other remote child. `get_subagent_result`, `subagent.instruct` and `subagent.stop` with that ID act on
-- the newest attempt.
ALTER TABLE runner.session ADD COLUMN failure_reason text NULL CHECK (failure_reason ~ '^[a-z][a-z0-9_]{0,63}$');
ALTER TABLE runner.session ADD COLUMN failure_detail text NULL CHECK (failure_detail ~ '^[a-z][a-z0-9_]{0,63}$');
-- `runner.session.retry_decided`: the hub's decision about a child a device refused for capacity before it worked, kept
-- once this device first saw it in `refused_children` (`subagents.retries.keep`): `attempt` (an attempt follows) or
-- `none` (no other device can take it); NULL: not decided yet - the hub lists a decision while the parent has not
-- ended, and the kept one also holds after the parent's end and without a hub.
ALTER TABLE runner.session ADD COLUMN retry_decided text NULL CHECK (retry_decided IN ('attempt', 'none'));
ALTER TABLE runner.remote_child ADD COLUMN retry_of uuid NULL;
CREATE INDEX remote_child_retry_of ON runner.remote_child (retry_of) WHERE retry_of IS NOT NULL;
