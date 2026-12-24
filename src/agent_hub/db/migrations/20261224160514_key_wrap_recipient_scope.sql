-- 20261224160514_key_wrap_recipient_scope: the lowest wrapped epoch of a device's scopes by an index of its wraps per scope
-- requires: 0001_hub
-- transaction: none
--
-- A device pull reads the lowest epoch of a wrap stored for the device for every scope of its view in one statement
-- (`agent_hub.device.pull.WRAPPED`, #2512, ADR-1191). By `key_wrap_recipient` (`recipient_id` alone) that read fetched
-- every wrap of the device from the table - those of every epoch of every scope, and those of the credential scopes
-- the view never asks for - and filtered them: at 24,000 wraps of the device among 223,000 it read 7,655 pages, 7 to 10
-- ms warm and 171 to 312 ms on a cold cache, over the bound of ADR-1191 (`test_pull_wraps_timing.py` and the cold
-- figures of its inventory entry V56). This index holds every column the read needs, so it reads only the index
-- entries of the view's scopes (`scope_id = ANY` as an index condition) without the table: 72 pages, 0.2 ms warm and
-- 1.0 to 2.1 ms cold. `scope_id` comes before `scope`, because the read names the scope IDs and not their kinds.
--
-- `key_wrap_recipient` stays as it is: the reads of a recipient's wraps with their bytes (`agent_hub.wraps.rules`) and
-- the deletes by recipient read the table anyway, and a wrap is written seldom, so the second index costs little.
--
-- As in 20261224094832_session_access_placed: `CREATE INDEX CONCURRENTLY` does not block the writers of the table, runs
-- outside a transaction block (`agent_hub.db.migrate`), and an interrupted build is dropped and built again by the next
-- run. An index holds no data of its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.key_wrap_recipient_scope;
CREATE INDEX CONCURRENTLY key_wrap_recipient_scope ON hub.key_wrap (recipient_id, scope_id, scope, epoch);
