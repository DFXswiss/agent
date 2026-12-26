-- 20261226123000_event_topics: the topics of an organization by their ID (ADR-1191, #2893)
-- transaction: none
--
-- A topic is a `topic.profile` event of the organization's scope whose `ref` is the topic's ID, so the list of an
-- organization's topics (`agent_hub.workflows.store.list_topics` with `every`, the route `topics/work` with `all=true`)
-- is the set of these `ref`s. No index holds the scope, the kind and the `ref` together, so the read fetched every such
-- event with its sealed body: 160 ms for 20,000 events on a cold cache. This partial index holds the `ref` alone, one
-- entry per creation or renaming of a topic; no other event touches it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.event while it reads it and cannot run in a transaction
-- block: it scans the table twice and waits for the transactions that could still use an older view of the table, so a
-- long transaction delays it. `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time, and a rerun after an interruption runs every statement again, so the drop at the start removes
-- only an invalid or complete `event_topics`. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.event_topics;
CREATE INDEX CONCURRENTLY event_topics ON hub.event (scope_id, ref) WHERE kind = 'topic.profile';
