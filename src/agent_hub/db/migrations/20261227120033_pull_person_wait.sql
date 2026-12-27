-- 20261227120033_pull_person_wait: Who a pull request waits for is a row of the hub, no label on GitHub (ADR-1517, ADR-695)
-- requires: 20261227090552_core_merge_rule
-- requires: 20261224101011_pull_record_pull_hub
--
-- Until now a label `waits-for:<login>` on GitHub recorded that a pull request waits for a named person, and the hub read
-- it from its rows of the pull requests. The platform publishes nothing on GitHub that is not about the code any more,
-- so the wait is a row here (`agent_hub.personwaits`), and no reader looks at the label.
--
-- `pull_id` is the row of the pull request in `hub.core_pull` or `hub.pull_record_pull` (no FK, since it is one of two;
-- the hub deletes neither, E-66). `login` is the GitHub login the label named, null for a pull request outside the core
-- repositories, of which the hub kept only that the label stood there. `ended_at` and `ended_by` are set once, by the
-- person whose setting of the pull request's auto-merge ended the wait; the row history keeps the row before
-- (rule E-66). The hub deletes no row.
--
-- The two INSERTs carry over every wait the hub knows of a pull request that is not merged, so no hold is lost; a closed
-- one may be opened again. A label without a login held nothing and is not carried over. Additive: the previous hub code
-- starts on this schema and goes on reading the label.

CREATE TABLE hub.pull_person_wait (
  pull_id  uuid        PRIMARY KEY,
  org_id   uuid        NOT NULL,
  login    text        NULL CHECK (length(login) BETWEEN 1 AND 255),
  set_at   timestamptz NOT NULL,
  ended_at timestamptz NULL,
  ended_by uuid        NULL,
  CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);

CREATE TRIGGER pull_person_wait_history AFTER UPDATE OR DELETE ON hub.pull_person_wait
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'pull_id', '', '', '');

INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at)
SELECT p.id, p.org_id, w.login, now()
FROM hub.core_pull p
CROSS JOIN LATERAL (
  SELECT btrim(substr(l, 11)) AS login FROM unnest(p.labels) WITH ORDINALITY u (l, place)
  WHERE lower(left(l, 10)) = 'waits-for:' AND btrim(substr(l, 11)) <> '' ORDER BY place LIMIT 1
) w
WHERE p.state <> 'merged';

INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at)
SELECT p.id, p.org_id, NULL, now()
FROM hub.pull_record_pull p
WHERE p.facts ->> 'waits_for' = 'true' AND p.state IS DISTINCT FROM 'merged';

REVOKE ALL ON hub.pull_person_wait FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pull_person_wait TO {writer};
