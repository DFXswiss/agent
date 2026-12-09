-- Children that run on another device than their parent (ADR-631 section 7, implementation step 4;
-- `agent_runner.subagents.remote`).
--
-- On the parent's device: `runner.remote_child`, one row per child the hub placed on another device (the registration
-- answered `child_elsewhere`): the child's session (`session_id`), its parent session, task, organization and
-- workgroup (`parent_id`, `task_id`, `org_id`, `wg_id`), the parent's `subagent.request` (`operation_id`), when this
-- device learned of the child (`created_at`), its state (`state`: `requested` until the hub lists it in
-- `remote_children`, then the state listed there, `stopped` when the hub does not list it from `fresh_s` after
-- `created_at` on) and when this device saw it end (`ended_at`); it is no `runner.session` row, so the reconcile, the
-- tick, `Turns` and the views of local children never see it. The turn ends its device reported are not in that row
-- but in `runner.remote_child_event`: the `session.output` events of such a child the inbox verified, and its
-- `session.status` marks naming the instruction a turn began with or ended with (`instruction_id`; `turn_end` set for
-- the end mark, which the child's device writes where it ends the turn itself), each with its event ID (`event_id`),
-- the child (`session_id`), its kind (`kind`) and its place in the child's own order (`scope_seq`), kept as received
-- (`sealed`, opened again only into memory) with the author's signing key (`author_sig`) and when this device received
-- it (`received_at`), for its result and pings; a turn ends at the end mark naming its instruction above its start
-- mark in `scope_seq`.
--
-- On the child's device: `runner.child_params`, the verified `operation.params` events of `subagent.request` and
-- `subagent.instruct` operations of other devices, each with its event ID (`event_id`), its operation
-- (`operation_id`), organization and workgroup (`org_id`, `wg_id`) and the session it names, the child's parent
-- (`session_id`), kept as received (`sealed`) with the author's signing key (`author_sig`) and when this device kept
-- it (`kept_at`), from which a child placed here takes its instructions once the hub lists them (`child_prompts`).
-- `runner.subagent_instruction.requested_model`: the `model_id` the `subagent.request` of such a child named, kept
-- with its first instruction, because this device has no operation row of its parent's request
-- (`subagents.instructions.requested_model`): a resumed child keeps its requested model and its model family's week
-- counts (HOT-31, ADR-641 section 6), as for a local child. NULL for every other row.
--
-- `runner.outbox` accepts the item `child_prompt` since `0073_child_prompt_item`.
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
    kind text NOT NULL CHECK (kind IN ('session.output', 'session.status')),
    turn_end text CHECK (turn_end IS NULL OR (turn_end = 'instruction_ended' AND kind = 'session.status')),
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

ALTER TABLE runner.subagent_instruction ADD COLUMN requested_model text;
