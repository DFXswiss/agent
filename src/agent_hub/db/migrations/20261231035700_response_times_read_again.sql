-- 20261231035700_response_times_read_again: the lists of response times the hub before refused are read again (ADR-2784)
-- requires: 20261226090000_core_lists
--
-- The hub code before this migration refused a list with the columns `max_ms` and `max_reason` as `unreadable`, and a
-- refused file is not read again until it changes. The mark goes from every list of response times, so the next pass of
-- `pulls.read` takes over the file; one that is unreadable for another reason is refused again.
--
-- No table changes, and the previous hub code reads the rows as before.

UPDATE hub.core_list SET refused_sha = NULL, refused = NULL WHERE list = 'response-times' AND refused = 'unreadable';
