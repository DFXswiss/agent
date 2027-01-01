-- 20270101220501_remote_child_end_ping: The ping ID a remote child's end was told with, and the stop its parent asked for
-- requires: 0079_remote_children
--
-- `runner.remote_child.end_ping`: the ID of the `subagent.finished` ping the end of the child was first told with
-- (`subagents.remote.Remote._ping`): the ID of its last turn, of the child, or one of its own for a release
-- (`turns.released_ping_id`); NULL until the end is told. It is kept before the ping goes out, and every later ping of
-- that end repeats it, also by a daemon started since: the parent drops a repeat only under the same ID.
-- `runner.remote_child.stop_asked`: whether the parent asked for the child's stop (`subagent.stop`,
-- `subagents.remote.Remote.stop`). Such an end is never told as a release, also when a daemon started since tells it.
ALTER TABLE runner.remote_child ADD COLUMN end_ping uuid NULL;
ALTER TABLE runner.remote_child ADD COLUMN stop_asked boolean NOT NULL DEFAULT false;
