-- 20261219200002_e93_evaluation_triggers: event-driven evaluation triggers (E-93 point 5)
-- requires: 20261219200000_e93_agent_db_authority
-- requires: 20261214110324_core_pulls
-- requires: 20261215213012_core_pull_facts
--
-- When the central sync writes new data to `hub.core_pull` that changes the merge decision
-- (state, head_sha, draft, merged_at, mergeable, ci, review results), the pull request's
-- evaluation must be re-assessed promptly. This trigger marks the pull request as needing
-- immediate evaluation, and the evaluation job's next pass picks it up.
--
-- The trigger fires after every INSERT or UPDATE on hub.core_pull that changes a
-- decision-relevant column. It resets the pull request's starvation `last_assessed_at`
-- to NULL, which makes the evaluation module pick it up first (ordered by NULLS FIRST).

CREATE FUNCTION hub.e93_evaluation_trigger() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  changed boolean;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;  -- a restore leaves evaluation rows as they were
  END IF;

  IF TG_OP = 'INSERT' THEN
    changed := true;
  ELSE
    -- Only trigger when a decision-relevant column actually changed
    changed := (NEW.state, NEW.head_sha, NEW.draft, NEW.merged_at, NEW.mergeable,
                NEW.ci, NEW.review1_result, NEW.review1_on_head,
                NEW.review2_result, NEW.review2_on_head, NEW.class, NEW.merge_ready)
               IS DISTINCT FROM
               (OLD.state, OLD.head_sha, OLD.draft, OLD.merged_at, OLD.mergeable,
                OLD.ci, OLD.review1_result, OLD.review1_on_head,
                OLD.review2_result, OLD.review2_on_head, OLD.class, OLD.merge_ready);
  END IF;

  IF changed THEN
    -- Mark the pull request for immediate re-evaluation:
    -- set the decision as no longer current and clear the last_assessed_at
    -- so the evaluation module picks it up first (NULLS FIRST ordering).
    UPDATE hub.core_pull_decision
      SET current = false
      WHERE repo_id = NEW.repo_id AND number = NEW.number;

    UPDATE hub.core_pull_starvation
      SET last_assessed_at = NULL
      WHERE repo_id = NEW.repo_id AND number = NEW.number;

    -- Also mark facts as needing rebuild when head changed
    IF TG_OP = 'INSERT' OR NEW.head_sha IS DISTINCT FROM OLD.head_sha THEN
      UPDATE hub.core_pull_facts
        SET source_read_at = NULL  -- forces rebuild on next pass
        WHERE repo_id = NEW.repo_id AND number = NEW.number;
    END IF;
  END IF;

  RETURN NULL;
END
$$;

REVOKE ALL ON FUNCTION hub.e93_evaluation_trigger() FROM PUBLIC;

CREATE TRIGGER e93_evaluation_changed AFTER INSERT OR UPDATE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.e93_evaluation_trigger();