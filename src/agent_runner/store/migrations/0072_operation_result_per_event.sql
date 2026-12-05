-- `runner.operation_result` keeps every verified `operation.result` event, keyed by its event (ADR-631 section 8,
-- `agent_runner.operations.results.keep`): one row per operation let a result another device of the workgroup forged
-- first withhold the one the hub attests for a handed `test.run`. The first event received still counts where no
-- author or event is named (`original_outcome`); the index serves that lookup.
ALTER TABLE runner.operation_result DROP CONSTRAINT operation_result_pkey;
ALTER TABLE runner.operation_result DROP CONSTRAINT operation_result_event_id_key;
ALTER TABLE runner.operation_result ADD CONSTRAINT operation_result_pkey PRIMARY KEY (event_id);
CREATE INDEX operation_result_operation ON runner.operation_result (operation_id, received_at, event_id);
