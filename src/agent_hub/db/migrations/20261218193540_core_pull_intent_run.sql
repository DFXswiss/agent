-- 20261218193540_core_pull_intent_run: the runs of the recorded GitHub writes of the hub's pull request orchestration (ADR-1661 step 5), append-only
--
-- The job `prflow.live` (`agent_hub.prflow.live`) carries out a recorded intent of `hub.core_pull_intent` that is a
-- GitHub write of the hub (`agent_hub.prflow.plan.WRITES`) through the hub's writer, once, and records how it ended:
-- `done`, `stale` (the pull request moved past the intent's head or closed before the write), `refused:<code>` (the
-- writer or GitHub refused it) or `failed` (an error the writer did not name). The key is the intent's key, unique per
-- organization, so the intent is carried out at most once; the hub's advisory lock of the key during the write keeps a
-- second hub process from writing it at the same time.
--
-- Metadata only (KONZEPT E-67): the key and a code, never a text of a person or of GitHub. The writer may only read
-- and insert; the row is never changed or deleted (E-66), and `hub.keep_row()` keeps any change the owner makes.
--
-- `hub.core_pull_intent` gets the mode `live`: an intent the job `prflow.shadow` records while the switch
-- `hub_pr_live` is on and the hub holds its writer. Only such an intent is carried out; a `shadow` intent stays a
-- record and is never carried out.

ALTER TABLE hub.core_pull_intent DROP CONSTRAINT core_pull_intent_mode_check;
ALTER TABLE hub.core_pull_intent ADD CONSTRAINT core_pull_intent_mode_check CHECK (mode IN ('shadow', 'live'));

CREATE TABLE hub.core_pull_intent_run (
  id       uuid        PRIMARY KEY,
  org_id   uuid        NOT NULL,
  key      text        NOT NULL CHECK (key ~ '^[0-9a-f]{{64}}$'),
  outcome  text        NOT NULL CHECK (outcome ~ '^(done|stale|failed|refused:[a-z0-9_]{{1,40}})$'),
  ran_at   timestamptz NOT NULL
);

CREATE UNIQUE INDEX core_pull_intent_run_key ON hub.core_pull_intent_run (org_id, key);

REVOKE ALL ON hub.core_pull_intent_run FROM PUBLIC;
GRANT SELECT, INSERT ON hub.core_pull_intent_run TO {writer};

CREATE TRIGGER core_pull_intent_run_history AFTER UPDATE OR DELETE ON hub.core_pull_intent_run
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
