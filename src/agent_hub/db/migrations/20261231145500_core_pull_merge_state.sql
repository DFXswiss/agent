-- 20261231145500_core_pull_merge_state: what holds the merge of a pull request, and whether a page calls it ready, stored before the request
-- requires: 20261222190503_core_pull_responsible_task
-- requires: 20261231000500_core_pull_shown_merge_hold
--
-- KONZEPT E-101: no request works out what a page shows. The reads of a pull request compared its row with the hub's
-- stored merge decision, its age and the time of the request; now they read four columns of `hub.core_pull`:
--   - `decision_hold`: what the hub's merge decision holds an open pull request with, whatever its own row says (`kind`
--     and `found` of the tree of the merge conditions), null while it holds nothing;
--   - `merge_hold`: the same while the row itself is `merge_ready`, else null: its own columns say why it waits;
--   - `shown_merge_ready`: the row is `merge_ready` and nothing holds it;
--   - `shown_class`: the class, `waiting` for a row of the class `merge_ready` that is held.
--
-- Two writers keep them. The trigger `core_pull_merge_state` sets them in the statement that writes the row: a new pull
-- request or a new head is not judged yet (`new_commit`), one whose `changed_at` moved is read again (`facts_waiting`),
-- each only in a repository the hub merges in (`coordinated`), and the three others follow `merge_ready`, `class` and
-- `decision_hold`. So no reader ever sees a decision of older facts than the row's. The job `evaluation.hold`
-- (`agent_hub.evaluation.hold`) writes `decision_hold` for everything no write of the row says: a new decision, a merge
-- freeze, the hub's switches and executor, a check of GitHub's merge commit, the merge policy and the age of the facts.
--
-- The columns are derived, so a change of them alone keeps no version (bump columns of `hub.keep_row()`) and moves no
-- `changed_at` (ADR-1316 P5): `hub.core_pull_changed()` is the function of `20261222190503_core_pull_responsible_task`
-- with the four among the columns whose change alone moves nothing.
--
-- The trigger is enabled always, so a writer in the replica role sets them as well. It reads one row of `hub.core_repo`
-- by its key and takes no lock. A backup restore (setting `agent_hub.restoring`) keeps the `decision_hold` it copies.
--
-- Back-fill: every open pull request of a coordinated repository is read again (`facts_waiting`) until the first pass of
-- the job, seconds after the start: no page calls one ready before the hub looked. The history trigger is dropped for it
-- and created again after it, in this file's transaction. The previous hub code runs on this schema unchanged: it
-- neither reads nor writes the columns.
--
-- Codes, numbers and branch names only. A migration reads two closing braces in a row as one (`agent_hub.db.migrate`),
-- so the texts of the JSON values keep a space between them.

DROP TRIGGER core_pull_history ON hub.core_pull;

ALTER TABLE hub.core_pull
  ADD COLUMN decision_hold     jsonb   CHECK (jsonb_typeof(decision_hold) = 'object'),
  ADD COLUMN merge_hold        jsonb   CHECK (jsonb_typeof(merge_hold) = 'object'),
  ADD COLUMN shown_merge_ready boolean NOT NULL DEFAULT false,
  ADD COLUMN shown_class       text;

CREATE OR REPLACE FUNCTION hub.core_pull_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.changed_at := COALESCE(NEW.changed_at, NEW.read_at);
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

-- PostgreSQL runs the triggers of one event in the order of their names: this one after `core_pull_changed`, whose
-- `changed_at` it reads
CREATE FUNCTION hub.core_pull_merge_state() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  again text;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    IF TG_OP = 'INSERT' THEN
      again := 'new_commit';
    ELSIF NEW.head_sha IS DISTINCT FROM OLD.head_sha THEN
      again := 'new_commit';
    ELSIF NEW.changed_at IS DISTINCT FROM OLD.changed_at THEN
      again := 'facts_waiting';
    END IF;
    IF again IS NOT NULL THEN
      NEW.decision_hold := CASE
        WHEN NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.id = NEW.repo_id AND r.coordinated) THEN NULL
        WHEN again = 'new_commit' THEN '{"kind": "same_commit", "found": {"code": "new_commit", "values": {} } }'::jsonb
        ELSE '{"kind": "fresh_facts", "found": {"code": "facts_waiting", "values": {} } }'::jsonb END;
    END IF;
  END IF;
  NEW.merge_hold := CASE WHEN NEW.merge_ready THEN NEW.decision_hold END;
  NEW.shown_merge_ready := NEW.merge_ready AND NEW.decision_hold IS NULL;
  NEW.shown_class := CASE WHEN NEW.class = 'merge_ready' AND NOT NEW.shown_merge_ready THEN 'waiting' ELSE NEW.class END;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_merge_state() FROM PUBLIC;
CREATE TRIGGER core_pull_merge_state BEFORE INSERT OR UPDATE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_merge_state();
ALTER TABLE hub.core_pull ENABLE ALWAYS TRIGGER core_pull_merge_state;

UPDATE hub.core_pull p SET decision_hold = CASE
    WHEN p.state = 'open' AND EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.id = p.repo_id AND r.coordinated)
    THEN '{"kind": "fresh_facts", "found": {"code": "facts_waiting", "values": {} } }'::jsonb END;
ALTER TABLE hub.core_pull ALTER COLUMN shown_class SET NOT NULL;

CREATE TRIGGER core_pull_history AFTER UPDATE OR DELETE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'read_at,written_by,delivery_seq,claimed,changed_at,responsible_task,decision_hold,merge_hold,shown_merge_ready,shown_class');
