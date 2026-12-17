-- 20261217193407_work_start_queue: Keep pending work VM starts unassigned at the hub until admission
-- requires: 20261217120940_placement_turn
-- The session identifies the authenticated caller. A waiting row has no destination.
CREATE TABLE hub.work_start (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  session_id uuid NOT NULL REFERENCES hub.session(id),
  caller uuid NOT NULL REFERENCES hub.device(id),
  ticket text NOT NULL CHECK (ticket ~ '^[0-9a-f]{16}$'),
  cpus integer NOT NULL CHECK (cpus BETWEEN 1 AND 64),
  memory_mib integer NOT NULL CHECK (memory_mib BETWEEN 1 AND 1048576),
  kind text NOT NULL CHECK (kind IN ('work','ci')),
  created_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  retry_at timestamptz NOT NULL,
  target uuid REFERENCES hub.device(id),
  closed_at timestamptz,
  CHECK (target IS NULL OR (target = caller AND closed_at IS NULL)),
  UNIQUE(session_id,ticket,caller,kind)
);
CREATE INDEX work_start_waiting ON hub.work_start(seq) WHERE closed_at IS NULL AND target IS NULL;
CREATE INDEX work_start_granted ON hub.work_start(target,expires_at) WHERE closed_at IS NULL AND target IS NOT NULL;
REVOKE ALL ON hub.work_start FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.work_start TO {writer};
GRANT USAGE ON SEQUENCE hub.work_start_seq_seq TO {writer};
