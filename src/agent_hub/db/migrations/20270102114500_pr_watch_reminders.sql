-- 20270102114500_pr_watch_reminders: the reminders of a conflict that stands still are counted and end, and the last clean read of a link is kept (ADR-608 section 7)
-- requires: 20261221213001_pr_watch_pull
--
-- Outside the core repositories the conflict watch reminds a resting task of a told conflict
-- (`agent_hub.contexts.watch`, "A conflict that stands still"). The reminders take the limits of the guard of open pull
-- requests (`agent_hub.openpulls.wakes.MAX_WAKES`, `MAX_TOTAL`), so they are counted where the conflict is kept.
--
-- `reminders`: the reminders of the told conflict since its own prompt. `reminders_total`: those of every head of the
-- link since its last clean read. A newer input of a person starts both anew.
--
-- `remind_limit_at`: when the hub recorded that the reminders are used up or that no session took the due one, null
-- while neither holds or once the conflict was told anew or ended;
-- the attention record of the task `remind_limit_task` is `blocked/pulls_unfinished` since. That column stays, so the
-- pass that derives such records again finds the task whose conflict ended.
--
-- `clean_at`: from when the newest report that read the link `clean` counts, the time of the report before it. An order
-- the guard made after it, at the present head, is one of the present conflict, which the watch then does not tell a
-- second time.
--
-- `reminded_at`, `reminded_task`: when a session of the task last took a reminder that named the conflict. A task has one
-- time for the reminders of all its conflicts, and the next one waits an interval after the newest of these. They stay
-- when the conflict ends or moves to a new head, since the prompt reached the session all the same.
--
-- `told_head`: the head of the core pull request a session was told of with `told_key`, which is sealed for the hub. A
-- prompt of an earlier head, also one reported after the push, then counts for no later one. Null outside the core
-- repositories and for what was told before this migration, which counts as told of the present head.
--
-- None of the columns is watched by the row history of the table (20261210092540_row_history). The defaults are
-- constants, so no row is rewritten, and the previous hub code runs on this schema unchanged.

ALTER TABLE hub.pr_link_watch
  ADD COLUMN reminders integer NOT NULL DEFAULT 0 CHECK (reminders >= 0),
  ADD COLUMN reminders_total integer NOT NULL DEFAULT 0 CHECK (reminders_total >= 0),
  ADD COLUMN remind_limit_at timestamptz NULL,
  ADD COLUMN remind_limit_task uuid NULL,
  ADD COLUMN clean_at timestamptz NULL,
  ADD COLUMN reminded_at timestamptz NULL,
  ADD COLUMN reminded_task uuid NULL,
  ADD COLUMN told_head text NULL;
