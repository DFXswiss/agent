-- 20261218204032_core_pull_changed_ci: a change of only a core pull request's CI rollup no longer moves its changed_at (ADR-1661 step 5)
-- requires: 20261218195431_core_pull_changed_own_status
-- requires: 20261215213012_core_pull_facts
--
-- The commit status `agent/hub` the live job of the hub's pull request orchestration writes (`agent_hub.prflow.live`)
-- is part of GitHub's CI rollup of the head, and the hub keeps that rollup as GitHub shows it: the webhook hand-off
-- (`agent_hub.pulls.handoff.recompute_head`) and the reconciliation (`agent_hub.pulls.store`) write the pull request's
-- `ci` and `ci_counts` with it, and the reader compares `ci` with GitHub's `statusCheckRollup` to find changed heads.
-- The trigger `core_pull_changed` moved `hub.core_pull.changed_at` for that write, so the hub's facts of the head went
-- stale after each of its own status writes (`hubfacts.fresh`), and the orchestration wrote `assessment_pending` and
-- then the real explanation again.
--
-- `hub.core_pull_changed()` is replaced with the function of `20261215213012_core_pull_facts`, unchanged except that
-- `ci` and `ci_counts` join the columns whose change alone moves nothing, and with them `class` and `merge_ready`,
-- which the hub derives from `ci` (`agent_hub.pulls.derive`: a failed rollup is the class `red`, and only a passed one
-- is merge-ready); every other input of those two is a column of the row whose change still moves `changed_at`, so
-- they move nothing of their own. A check of the head still moves `changed_at`
-- through its own row (`hub.core_pull_changed_by()`, which since `20261218195431_core_pull_changed_own_status` leaves
-- out only the status `agent/hub`). The trigger and the function's rights stay as they are (`CREATE OR REPLACE` keeps
-- both). No row is written.

CREATE OR REPLACE FUNCTION hub.core_pull_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.changed_at := COALESCE(NEW.changed_at, NEW.read_at);
  ELSIF (to_jsonb(NEW) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at', 'ci', 'ci_counts',
        'class', 'merge_ready'])
      IS DISTINCT FROM
      (to_jsonb(OLD) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at', 'ci', 'ci_counts',
        'class', 'merge_ready']) THEN
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.read_at);
  ELSE
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.changed_at);  -- a check or review comment set it, never back
  END IF;
  RETURN NEW;
END
$$;
