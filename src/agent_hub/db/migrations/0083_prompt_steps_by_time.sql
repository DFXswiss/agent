-- 0083_prompt_steps_by_time: since when a step of a main session delivers only a prompt the hub received before it
-- (`agent_hub.sessions.prompts`, "Delivery"; 03-api.md section 4.6.4).
--
-- One row: the time this migration ran. Steps received before it are counted as before (each takes the next prompt),
-- so the routing of every session recorded under the counting rule stays as it was - a session whose history holds a
-- turn counted without a prompt of a person keeps its delivered prompts delivered, and nothing is delivered twice.
-- Steps received after it take the next prompt only when the hub received that prompt before the step.
-- Additive: an older hub ignores the table.

CREATE TABLE hub.prompt_steps_by_time (
  only_row boolean     PRIMARY KEY DEFAULT true CHECK (only_row),
  since    timestamptz NOT NULL
);

INSERT INTO hub.prompt_steps_by_time (only_row, since) VALUES (true, now());

REVOKE ALL ON hub.prompt_steps_by_time FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.prompt_steps_by_time TO {writer};
