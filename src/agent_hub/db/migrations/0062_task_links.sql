-- 0062_task_links: links between two tasks of one organization (ADR-455 section 4; 02-data-model.md section 2.4,
-- 03-api.md section 4.6).
--
-- A link is plaintext metadata - two task IDs, a kind code, the user who made it and the time - so the hub keeps it and
-- shows it on both tasks without a scan of sealed events. `blocks` reads "is blocked by" and `duplicates` "is duplicated
-- by" from the other task; `relates` reads the same from both, so it exists once per unordered pair
-- (`task_link_relates`). The same pair and kind exist once; a task never links
-- to itself. A deleted task deletes its links. `task_link_to` serves the links that point at a task; the unique
-- constraint serves those that start at it.

CREATE TABLE hub.task_link (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  from_task_id  uuid        NOT NULL REFERENCES hub.task (id) ON DELETE CASCADE,
  to_task_id    uuid        NOT NULL REFERENCES hub.task (id) ON DELETE CASCADE,
  kind          text        NOT NULL CHECK (kind IN ('relates', 'blocks', 'duplicates')),
  created_by    uuid        NOT NULL,
  created_at    timestamptz NOT NULL,
  UNIQUE (from_task_id, to_task_id, kind),
  CHECK (from_task_id <> to_task_id)
);

CREATE INDEX task_link_to ON hub.task_link (to_task_id);
-- `relates` reads the same from both tasks: one link per unordered pair
CREATE UNIQUE INDEX task_link_relates ON hub.task_link (LEAST(from_task_id, to_task_id), GREATEST(from_task_id, to_task_id))
  WHERE kind = 'relates';

REVOKE ALL ON hub.task_link FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.task_link TO {writer};
