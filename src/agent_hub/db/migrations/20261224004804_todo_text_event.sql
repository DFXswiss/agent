-- 20261224004804_todo_text_event: the event of the sealed text of a to-do of origin `order` (docs/platform/pull-request-records.md, "How the to-do list is built")
-- requires: 20261223213000_pull_record_pull
--
-- A task's creation may carry the to-dos of its order (`POST /v1/tasks`, switch `task_todos` of
-- `src/agent_hub/features.json`; off: nothing writes or reads the new column). Their texts are sealed events `task.todo`
-- that the creation stores in the same transaction; a repetition of the creation must name exactly those events, in
-- their order, so each such to-do keeps the ID of its text's event.
--
-- - `task_todo_item.text_event_id`: the ID of the event `task.todo` the creation stored as the to-do's text (an ID, never
--   the text; the hub never opens the event). Set only for a to-do of origin `order` (`task_todo_item_text_event`), at
--   its insert, and never changed, so the history trigger `task_todo_item_history` needs no new watched column. Every
--   existing row has none, so the CHECK holds for them. No index: it is read only with the row, by the task's range of
--   `task_todo_item_position`.
--
-- No grant changes; no foreign key cascades.

ALTER TABLE hub.task_todo_item
  ADD COLUMN text_event_id uuid NULL,
  ADD CONSTRAINT task_todo_item_text_event CHECK (text_event_id IS NULL OR origin = 'order');
