-- 20270101220501_model_list_indexes: the earliest time a stored model list names and the candidates of an owner, each by an index (ADR-5092, ADR-1191)
-- requires: 20270101113202_org_model_list
-- requires: 20261222133005_access_candidate
--
-- The job `models.lists_named` (`agent_hub.models.lists`) reads two things that a measurement at a volume found read by
-- a sequential scan (`tests/platform/hub/models/test_model_lists_timing.py`):
--
-- - `org_model_list_due`: after each pass it asks for the earliest time a stored row names that is still to come
--   (`NEXT_DUE`), to wait for exactly that moment. The index holds only the rows that name a time, in the order of that
--   time, so the statement reads one entry.
-- - `access_candidate_owner`: a named organization stands for the organizations whose prepared candidate list holds a
--   record it owns or a record of one of its members (`NAMED`). The index finds the rows of an owner; until now the
--   table had an index by organization and by record only.
--
-- `hub.org_model_list` is new in this release and empty when the index is made. `hub.access_candidate` is a derived
-- table of one row per organization, mode and release: its index is made in the time of one read of it. Additive: the
-- previous hub code neither reads nor needs the indexes.

CREATE INDEX org_model_list_due ON hub.org_model_list (due_at) WHERE due_at IS NOT NULL;

CREATE INDEX access_candidate_owner ON hub.access_candidate (owner_id);
