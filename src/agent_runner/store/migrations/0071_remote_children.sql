-- Children that run on another device than their parent (ADR-631 section 7, implementation step 4;
-- `agent_runner.subagents.remote`).
--
-- On the parent's device: `runner.remote_child`, one row per child the hub placed on another device (the registration
-- answered `child_elsewhere`), with the state the hub lists for it (`remote_children`) and the turn ends its device
-- reported; it is no `runner.session` row, so the reconcile, the tick, `Turns` and the views of local children never
-- see it. `runner.remote_child_event`: the `session.output` and `session.hook` events of such a child the inbox
-- verified, and its `session.status` marks naming the instruction a turn began with (`instruction_id`), kept as received
-- with the author's signing key (opened again only into memory), for its result and pings; a turn's end belongs to the
-- instruction of the mark below it in `scope_seq` (the child's own order).
--
-- On the child's device: `runner.child_params`, the verified `operation.params` events of `subagent.request` and
-- `subagent.instruct` operations of other devices, kept as received, from which a child placed here takes its
-- instructions once the hub lists them (`child_prompts`).
--
-- `runner.outbox` accepts the item `child_prompt`.
CREATE TABLE runner.remote_child (
    session_id uuid PRIMARY KEY,
    parent_id uuid NOT NULL,
    task_id uuid NOT NULL,
    org_id uuid NOT NULL,
    wg_id uuid NOT NULL,
    operation_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    state text NOT NULL DEFAULT 'requested',
    ended_at timestamptz
);
CREATE INDEX remote_child_parent ON runner.remote_child (parent_id);

CREATE TABLE runner.remote_child_event (
    event_id uuid PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES runner.remote_child (session_id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('session.output', 'session.hook', 'session.status')),
    turn_end text CHECK (turn_end IN ('Stop', 'StopFailure')),
    instruction_id uuid CHECK ((kind = 'session.status') = (instruction_id IS NOT NULL)),
    scope_seq bigint NOT NULL,
    author_sig text NOT NULL,
    sealed jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX remote_child_event_session ON runner.remote_child_event (session_id, scope_seq);

CREATE TABLE runner.child_params (
    event_id uuid PRIMARY KEY,
    operation_id uuid NOT NULL,
    org_id uuid NOT NULL,
    wg_id uuid NOT NULL,
    session_id uuid NOT NULL,
    author_sig text NOT NULL,
    sealed jsonb NOT NULL,
    kept_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt'
    )
);
