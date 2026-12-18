-- 20261218195431_core_pull_changed_own_status: the hub's own commit status agent/hub no longer moves a core pull request's changed_at (ADR-1661 step 5)
-- requires: 20261215213012_core_pull_facts
--
-- The live job of the hub's pull request orchestration (`agent_hub.prflow.live`, ADR-1661 step 5) writes the commit
-- status `agent/hub` on a head. GitHub delivers it back, the webhook hand-off keeps it as a `hub.core_check` row of
-- the kind `status` (`agent_hub.pulls.handoff`), and the trigger `core_check_changed` moved `hub.core_pull.changed_at`
-- for it. The hub's facts of the head were then older than the newest change (`hubfacts.fresh` false), the assessor
-- answered nothing, the job wrote `assessment_pending`, and after the next build the real explanation again: a loop
-- of writes the hub caused itself.
--
-- `hub.core_pull_changed_by()` is replaced with the function of `20261215213012_core_pull_facts`, unchanged except
-- that a commit status named `agent/hub` (`agent_hub.automerge.rules.checks.HUB_STATUS`) never moves `changed_at`. The
-- row itself stays in `hub.core_check`, and the pull request's CI rollup (`ci`, `ci_counts`) keeps counting it, as
-- GitHub's `statusCheckRollup` does, which the reader compares it with; that rollup's change alone moves nothing since
-- `20261218204032_core_pull_changed_ci`. The facts of auto-merge and the merge and approval gates leave the context out
-- where they judge checks (`hubfacts.HUB_STATUS`). The triggers and the function's rights stay as they are
-- (`CREATE OR REPLACE` keeps both). No row is written.

CREATE OR REPLACE FUNCTION hub.core_pull_changed_by() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;  -- a restore writes `changed_at` as it was kept
  END IF;
  IF TG_TABLE_NAME = 'core_check' THEN
    IF NEW.kind = 'status' AND NEW.name = 'agent/hub' THEN
      RETURN NULL;  -- the hub's own explanation is no change of the head it explains
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.status, NEW.conclusion) IS NOT DISTINCT FROM (OLD.status, OLD.conclusion) THEN
      RETURN NULL;
    END IF;
    UPDATE hub.core_pull SET changed_at = NEW.read_at
      WHERE repo_id = NEW.repo_id AND head_sha = NEW.head_sha AND (changed_at IS NULL OR changed_at < NEW.read_at);
    RETURN NULL;
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.run, NEW.head_sha, NEW.result, NEW.defects)
      IS NOT DISTINCT FROM (OLD.run, OLD.head_sha, OLD.result, OLD.defects) THEN
    RETURN NULL;
  END IF;
  UPDATE hub.core_pull SET changed_at = NEW.read_at
    WHERE repo_id = NEW.repo_id AND number = NEW.number AND (changed_at IS NULL OR changed_at < NEW.read_at);
  RETURN NULL;
END
$$;
