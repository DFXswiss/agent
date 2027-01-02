-- 20261230141308_core_list_maximum: the maximum response time a row of a list names (ADR-4525)
-- requires: 20261226090000_core_lists
--
-- `core_list_row.maximum` is the `max_ms` of an endpoint's row in ms, NULL for a row that names none: a list from
-- before the column, a test run, or a text that is no number above 0. Such a row is judged by the default of the hub's
-- build.
--
-- The hub code before this migration refused a list with the columns `max_ms` and `max_reason` as `unreadable`, and a
-- refused file is not read again until it changes. Hub code that takes over the two columns without this one holds the
-- file, and a held file is not read again either: its rows would name no maximum. So both marks go from every list of
-- response times, at most two rows per core repository, and `pulls.read` reads each file again; one that is unreadable
-- for another reason is refused again. The rows stay, and the read writes only those that differ.
--
-- Additive: the previous hub code neither reads nor writes the column.

ALTER TABLE hub.core_list_row ADD COLUMN maximum double precision CHECK (maximum > 0);

UPDATE hub.core_list SET blob_sha = NULL, written_at = NULL, refused_sha = NULL, refused = NULL
WHERE list = 'response-times';
