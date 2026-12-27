-- 20261226100834_orchestrator_mission_history: the history keeps the sealed text of the mission of a user's orchestrators
-- requires: 20261222135549_credential_digest
--
-- The mission of a user's orchestrators is four credential records (`orchestrator_mission`, `orchestrator_repositories`,
-- `orchestrator_instructions`, `orchestrator_state`): the user's own words, no secret. A new version overwrites the row,
-- so the history keeps the sealed text of the former one, as it does for the personal rules (KONZEPT E-66); of every
-- other kind it still keeps no ciphertext. `hub.credential` names no kind in a CHECK and needs no other change.
--
-- Both triggers are replaced in this file's transaction, so no write meets the table without one. Additive: the previous
-- hub code starts on this schema and stores no record of the new kinds.

DROP TRIGGER credential_history_rules ON hub.credential;
DROP TRIGGER credential_history ON hub.credential;
CREATE TRIGGER credential_history_rules BEFORE UPDATE OR DELETE ON hub.credential
  FOR EACH ROW
  WHEN (OLD.kind IN ('orchestrator_instructions', 'orchestrator_mission', 'orchestrator_repositories',
    'orchestrator_state', 'personal_rules'))
  EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'id', 'record_digest', '', '');
CREATE TRIGGER credential_history BEFORE UPDATE OR DELETE ON hub.credential
  FOR EACH ROW
  WHEN (OLD.kind NOT IN ('orchestrator_instructions', 'orchestrator_mission', 'orchestrator_repositories',
    'orchestrator_state', 'personal_rules'))
  EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'id', 'ct,record_digest', '', '');
