-- 20261221084416_session_combination: the own combination of a review subagent of the second program (ADR-1882)
-- requires: 20261212110500_agent_combinations
--
-- ADR-1882 section 4: a review subagent that runs the preferred Review 2 model of an accepted second program for a
-- task of the first program is its own session with its own combination; the task keeps its pin
-- (`hub.task_combination`, ADR-1027 section 6) for every other session. `hub.session_combination` holds that
-- combination for exactly such a child: written once in the registration that creates the child
-- (`agent_hub.agents.review_child.pin`), never changed (the trigger refuses every update, as for the task's pin), and
-- read before the task's pin wherever the hub decides for a session (placement, access, quota keys, the device state,
-- the relay, the outside claims of production logs). Only the second program's combinations are allowed here. The
-- table is new and additive: the previous hub code starts on this schema and never reads it. It holds IDs, names of a
-- program, a family, an access kind and a model number, no personal data, and the hub deletes no row (rule E-66).

CREATE TABLE hub.session_combination (
  session_id      uuid        PRIMARY KEY REFERENCES hub.session (id) ON DELETE CASCADE,
  agent_program   text        NOT NULL,
  provider_family text        NOT NULL,
  access_kind     text        NOT NULL,
  model_id        text        NOT NULL CHECK (model_id ~ '^[a-z0-9][a-z0-9.-]{{0,63}}$'),
  created_at      timestamptz NOT NULL,
  CONSTRAINT session_combination_allowed CHECK ((agent_program, provider_family, access_kind) IN (
    ('codex-app-server', 'openai', 'subscription'), ('codex-app-server', 'openai', 'api_key')))
);

CREATE FUNCTION hub.session_combination_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'the combination of session % never changes', OLD.session_id;
END
$$;
REVOKE ALL ON FUNCTION hub.session_combination_fixed() FROM PUBLIC;

CREATE TRIGGER session_combination_fixed BEFORE UPDATE ON hub.session_combination
  FOR EACH ROW EXECUTE FUNCTION hub.session_combination_fixed();
CREATE TRIGGER session_combination_history AFTER UPDATE OR DELETE ON hub.session_combination
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'session_id', '', '', '');

REVOKE ALL ON hub.session_combination FROM PUBLIC;
GRANT SELECT, INSERT ON hub.session_combination TO {writer};
