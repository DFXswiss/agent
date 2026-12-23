-- 20261223213040_platform_prompt_refused: the guest's refusal of a prompt the runner wrote, and the notice an early stop's continuation answers, for its outcome (#2335)
-- requires: 20261214083159_conflict_fix_priority
-- `refused_at` of a prompt the runner wrote for a main session (`runner.platform_prompt`): the time the runner applied
-- the guest's `session.state prompt_refused` with that prompt's ID, any reason (`delivery_failed`, `unregistered`),
-- set by the state observer `agent_runner.credentials.session_state` while the prompt is not accepted. A continuation of
-- an early stop that a guest of the change `WORK-THROUGH-HANDOVER` took with its turn is reported only once settled
-- (`agent_runner.notices.delivery.settled`): accepted, or refused - before this column a refused one was never settled
-- and was given up unreported (Review 1 of #2335, finding 4). A new hand-over of the same prompt clears it
-- (`agent_runner.credentials.acting.continuation`).
-- `notice_id`, `notice_covers` and `notice_turn` bind such a continuation to the hub's notice it answers: written in
-- the transaction that checked the guest, before the registration is sent (`agent_runner.notices.delivery.hand`), and
-- cleared once the hub took the outcome, the guest refused the registration, or the daemon gave it up
-- (`agent_runner.notices.delivery.unbind`). Kept in the store and not only in the daemon's memory, so the outcome
-- reaches the hub also after a lost answer of the guest and after a restart of the daemon (Review 2 of #2335, finding
-- 4). The partial index `platform_prompt_notice` holds only bound rows, so the daemon's read of them
-- (`agent_runner.notices.delivery.bound`, the oldest first, bounded) stays small. The columns hold IDs and a count, no
-- content; the task wipe removes the row with the session. Additive: older code ignores them.
ALTER TABLE runner.platform_prompt ADD COLUMN refused_at timestamptz;
ALTER TABLE runner.platform_prompt ADD COLUMN notice_id uuid;
ALTER TABLE runner.platform_prompt ADD COLUMN notice_covers uuid[];
ALTER TABLE runner.platform_prompt ADD COLUMN notice_turn integer;
CREATE INDEX platform_prompt_notice ON runner.platform_prompt (created_at, prompt_id) WHERE notice_id IS NOT NULL;
