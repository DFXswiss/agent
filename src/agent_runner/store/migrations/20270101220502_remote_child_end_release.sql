-- 20270101220502_remote_child_end_release: Whether a remote child's end was told as a release
-- requires: 20270101220501_remote_child_end_ping
--
-- `runner.remote_child.end_release`: whether the end of the child was first told as a release, a ping with an ID of
-- its own that wakes nobody (`subagents.remote.Remote._ping`, `turns.released_ping_id`). It is kept together with
-- `end_ping`, before the ping goes out, and every later ping of that end sends both as kept, also by a daemon started
-- since: the instructions of the child may read differently then, and the ID and the wake computed from them anew
-- would tell the same end a second time. NULL until the end is told, and for an end a runner before this migration
-- kept: that one is a release when its kept ID is the one of a release.
ALTER TABLE runner.remote_child ADD COLUMN end_release boolean NULL;
