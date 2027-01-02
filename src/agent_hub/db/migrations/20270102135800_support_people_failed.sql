-- 20270102135800_support_people_failed: which organizations could not be told that a person joined or left support (ADR-096)
-- requires: 20270102014000_support_people_due
--
-- An organization that the job `support.tell_people` could not tell stays in `org_ids` for the next pass. Whether it only
-- waits or its last try failed stood in the hub's log alone; `GET /v1/orgs/{org}/support` shows it from this column.
--
-- - `failed_ids`: the organizations of `org_ids` whose last try failed; one that is told leaves both.
--
-- Additive only: every stored row gets the empty list. The previous hub code neither reads nor writes the column; while
-- it runs beside this one, an organization it tells can stay here, which nobody reads once it left `org_ids`.

ALTER TABLE hub.support_people_due ADD COLUMN failed_ids uuid[] NOT NULL DEFAULT '{}';
