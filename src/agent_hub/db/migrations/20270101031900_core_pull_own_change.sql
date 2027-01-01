-- 20270101031900_core_pull_own_change: A writer's own later time of a core pull request's change is kept (ADR-3826, fourth amendment)
-- requires: 20261231145500_core_pull_merge_state
--
-- A push and a reconciliation that finds a branch elsewhere change every open pull request into it and say when
-- (`changed_at`). The trigger kept a writer's own time only in an update that changes no other column of the row, so both
-- wrote every row twice while routes of the Agent API waited for these rows (`agent_hub.pulls.locks`).
--
-- `hub.core_pull_changed()` is replaced with the function of `20261231145500_core_pull_merge_state`, unchanged
-- except for its second branch: a written `changed_at` later than both the kept one and the row's `read_at` stays,
-- whatever else the update changes. That is the newest time either of the other two branches could give, so no
-- `changed_at` goes back and none is missed, and the two rows need not be compared. Every other writer leaves the column
-- alone or writes it without another column, and gets the value it got before.
--
-- The trigger and the rights of the function stay (`CREATE OR REPLACE`). No row is written.

CREATE OR REPLACE FUNCTION hub.core_pull_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.changed_at := COALESCE(NEW.changed_at, NEW.read_at);
  ELSIF NEW.changed_at > GREATEST(OLD.changed_at, NEW.read_at) THEN
    RETURN NEW;  -- the writer's own time, later than any the trigger would give
  ELSIF (to_jsonb(NEW) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at', 'ci', 'ci_counts',
        'class', 'merge_ready', 'responsible_task', 'decision_hold', 'merge_hold', 'shown_merge_ready', 'shown_class'])
      IS DISTINCT FROM
      (to_jsonb(OLD) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at', 'ci', 'ci_counts',
        'class', 'merge_ready', 'responsible_task', 'decision_hold', 'merge_hold', 'shown_merge_ready', 'shown_class']) THEN
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.read_at);
  ELSE
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.changed_at);  -- a check or review comment set it, never back
  END IF;
  RETURN NEW;
END
$$;
