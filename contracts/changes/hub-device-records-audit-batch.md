# One audit row per batch of work VM and operation records

Description only, no change of a schema: `audit/event.append_batch.json` names `workvm.run`, `workvm.state`,
`operation.params` and `operation.result` among the kinds the hub's audit job summarises (ADR-063 section 4, addendum
of 2026-12-15).
A stored event of these kinds gets no `event.append` row of its own any more; it is counted in the
`event.append_batch` row of its session, author device and scope.
The records of an operation carry the operation's task and session, so they count in the row of that session; only an
operation without a session is counted in a row with the session empty, and the task empty when it names none.
Rows written before stay as they are.
