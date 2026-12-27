-- 20261226100841_audit_account_credential: the index of the versions of one own credential record in the account audit
-- transaction: none
--
-- `GET /v1/me/audit` with `credential` lists the versions of one own credential record
-- (`agent_hub.audit.query.CREDENTIAL_VERSIONS`), newest first: the rows `credential.put` the user or an agent of the user
-- wrote for it outside an organization. The indexes by target (`audit_org_target_newest`,
-- `audit_org_target_action_newest`) hold the rows of organizations only. This one holds the account's rows of that one
-- action, by the user, the record and `(- seq)`, an order no other index of these rows returns: a page reads its own rows
-- and no others, and the ID of another person's record finds nothing. Every credential write outside an organization adds
-- one entry, no other audit row does.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_account_credential;
CREATE INDEX CONCURRENTLY audit_account_credential ON hub.audit (actor_id, target_id, (- seq))
  WHERE org_id IS NULL AND action = 'credential.put';
