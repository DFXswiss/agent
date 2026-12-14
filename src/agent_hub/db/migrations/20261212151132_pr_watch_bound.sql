-- 20261212151132_pr_watch_bound: the conflict watch tells within a bound or says why not (ADR-608)
-- requires: 0093_pr_watch
--
-- ADR-608, amendment of 2026-12-12 (02-data-model.md section 2.4, 03-api.md section 6.1 `GET`/`POST
-- /v1/device/pr-watch`, `agent_hub.contexts.watch`). Two columns of `hub.pr_link_watch`:
--
-- `conflict_at`: the hub's time the conflict became untold - its first report, or the first report of a newer key once
-- a session of the watching task was told of the key it replaces; a newer key of a conflict nobody was told of keeps
-- it, as the key binds the base tip (`watch._watch`). `conflict_since` spans every key. The hub orders the device to tell a conflict that no session of the task was told of
-- for `watch.TELL_AFTER_S` itself (`tell` of the assignment), and calls such a conflict untold after `watch.BOUND_S`.
-- A row already in a conflict takes `conflict_since`, the earliest time its key can have been reported first. The
-- previous hub code writes rows during the deployment without the column, so it leaves `conflict_at` as it was: the
-- code reads `GREATEST(conflict_at, conflict_since)` (`watch._CONFLICT_AT`; `GREATEST` skips a null). A row without
-- `conflict_at` counts from `conflict_since`; a conflict that code starts after a settled state has a `conflict_since`
-- newer than a `conflict_at` left from an earlier conflict and counts from it; a newer key that code reports within a
-- running conflict counts from the earlier key's `conflict_at` - told and bounded sooner, never later.
--
-- `reason`: why the device's last report did not read the link (`checking`) or did not tell its conflict (`conflict`),
-- as the device reported it (`watch.DEVICE_REASONS`); null when it gave none, and for every settled state.
--
-- Neither column is watched by the row history of the table (20261210092540_row_history): the untold reasons are
-- audited (`pr.conflict` with the event `untold` and its reason), and `conflict_at` follows from the kept conflict keys. The previous
-- hub code writes the same rows without the two columns, so it runs on this schema unchanged.

ALTER TABLE hub.pr_link_watch
  ADD COLUMN conflict_at timestamptz NULL,
  ADD COLUMN reason text NULL CHECK (reason IN ('pending', 'unopened', 'owner_gone', 'no_owner', 'identity',
    'not_connected', 'repo_not_allowed', 'quota', 'github', 'failed', 'handed', 'waiting', 'in_turn', 'keeper'));

UPDATE hub.pr_link_watch SET conflict_at = conflict_since WHERE state = 'conflict';
