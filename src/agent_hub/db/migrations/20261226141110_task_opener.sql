-- 20261226141110_task_opener: the person who opened a task kept with the task, so the costs look up no event for it
--
-- A task without an assignee belongs to the author of its first `task.meta` by a user or an agent in the task's own
-- workgroup (ADR-1010 section 3, `agent_hub.costs.attribution`). The cost monitoring and the AI value overview looked
-- that event up for each such task of a span: 18,400 lookups in `hub.event` when no task has an assignee.
--
-- `hub.task.opener_id` holds that author. It never changes once there is one: an event is append-only and takes a higher
-- `scope_seq` than every event of its scope before it, no cleanup removes a `task.meta` (`hub.refuse_change`), and a task
-- keeps its workgroup. The hub writes it with the task (`agent_hub.tasks.service.create_task`); the job `costs.openers`
-- (`agent_hub.costs.openers`) enters it for the tasks stored before, a bounded number per transaction. NULL says "not
-- entered": the reader then looks the event up as before. So it is right for a task stored by the previous hub code, by
-- a restore of an older export, or without such an event. For a task captured by an operation (`request_operation_id`)
-- it stays NULL, because its owner counts as the opener.
--
-- Rollout. Additive only: one nullable column without a default, so no row is rewritten and no index is built; the lock
-- of `hub.task` is held for the change of the catalog alone. The previous hub code runs on this schema unchanged.

ALTER TABLE hub.task ADD COLUMN opener_id uuid NULL;
