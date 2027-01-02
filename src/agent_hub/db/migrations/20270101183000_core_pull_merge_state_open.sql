-- 20270101183000_core_pull_merge_state_open: only an open pull request has something that holds its merge
-- requires: 20261231145500_core_pull_merge_state
--
-- `hub.core_pull.decision_hold` is what the hub's merge decision holds an open pull request with (02-data-model.md). The
-- trigger of `20261231145500_core_pull_merge_state` wrote `new_commit` also into a row that a read stored closed or merged
-- the first time, and `facts_waiting` into one that ended, and the job `evaluation.hold` reads open rows alone, so it
-- stayed. Now a row that is not open has none. One that opens again is read again as before: its state moved
-- `changed_at`.
--
-- Nothing is filled in: a page shows what holds a merge only while the row is `merge_ready`, which none that ended is, so
-- an older value of such a row says nothing anywhere, and its next write ends it. The function alone is replaced: the file
-- takes no lock on the table and reads no row. The previous hub code runs on this schema unchanged.
--
-- A migration reads two closing braces in a row as one (`agent_hub.db.migrate`), so the texts of the JSON values keep a
-- space between them.

CREATE OR REPLACE FUNCTION hub.core_pull_merge_state() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  again text;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    IF NEW.state <> 'open' THEN
      NEW.decision_hold := NULL;
    ELSIF TG_OP = 'INSERT' THEN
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
