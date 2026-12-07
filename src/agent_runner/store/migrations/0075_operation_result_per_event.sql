-- `runner.operation_result` keeps every verified `operation.result` event, keyed by its event (ADR-631 section 8,
-- `agent_runner.operations.results.keep`): one row per operation let a result another device of the workgroup forged
-- first withhold the one the hub attests for a handed `test.run`. The first event received still counts where no
-- author or event is named (`original_outcome`); the index serves that lookup. Per operation the first event of each
-- author is kept and a further one of the same author is dropped: a device writes one final result per operation, so
-- the rows of an operation stay at most the devices of its workgroup that wrote one, and no device hides another's.
ALTER TABLE runner.operation_result DROP CONSTRAINT operation_result_pkey;
ALTER TABLE runner.operation_result DROP CONSTRAINT operation_result_event_id_key;
ALTER TABLE runner.operation_result ADD CONSTRAINT operation_result_pkey PRIMARY KEY (event_id);
CREATE INDEX operation_result_operation ON runner.operation_result (operation_id, received_at, event_id);
CREATE UNIQUE INDEX operation_result_author ON runner.operation_result (operation_id, (sealed->'header'->>'author'));
