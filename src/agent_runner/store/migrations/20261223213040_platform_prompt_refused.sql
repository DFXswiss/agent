-- 20261223213040_platform_prompt_refused: the guest's refusal of a prompt the runner wrote, and the notice an early stop's continuation answers, for its outcome (#2335)
-- requires: 20261214083159_conflict_fix_priority
-- `refused_at` of a prompt the runner wrote for a main session (`runner.platform_prompt`): the time the runner applied
-- the guest's `session.state prompt_refused` with that prompt's ID, any reason (`delivery_failed`, `unregistered`),
-- set by the state observer `agent_runner.credentials.session_state` while the prompt is not accepted. A continuation of
-- an early stop that a guest of the change `WORK-THROUGH-HANDOVER` took with its turn is reported only once settled
-- (`agent_runner.notices.delivery.settled`): accepted, or refused - before this column a refused one was never settled
-- and was given up unreported (Review 1 of #2335, finding 4). A new hand-over of the same prompt, one that is not bound
-- to a notice, clears it (`agent_runner.credentials.acting.continuation`); a registration again of a bound one keeps it
-- (Review 2 of #2335 at 80407f6, finding 6).
-- `notice_id`, `notice_covers` and `notice_turn` bind such a continuation to the hub's notice it answers: written in
-- the transaction that checked the guest, before the registration is sent (`agent_runner.notices.delivery.hand`), and
-- cleared once the hub took the outcome or answered `404`, or the guest refused the registration
-- (`agent_runner.notices.delivery.unbind`); the device never gives a binding up by a count of its own. Kept in the
-- store and not only in the daemon's memory, so the outcome reaches the hub also after a lost answer of the guest and
-- after a restart of the daemon (Review 2 of #2335, finding 4). `notice_not_before`: the time before which the outcome
-- is not reported again, the hub's own `Retry-After` of a refusal of that report, so a restart of the daemon keeps it
-- (Review 2 of #2335 at 80407f6, finding 7); cleared with the binding. `notice_registered_vm`: the VM
-- (`runner.session.vm_id`) whose guest answered the registration of the bound continuation with `2xx`, null while
-- none did (written by `agent_runner.notices.delivery.hand` and `again`, cleared by a new binding and with the
-- binding): only a registration the guest of the session's current VM confirmed is registered again marked `again`;
-- an unconfirmed one, or one a guest of another VM confirmed before the session moved (a resume on another VM,
-- `prompts.resume`), again as at the hand-over, so a registration that never reached the current guest is not lost
-- (Review 2 of #2335 at 4872965, finding 2; Review 1 of #2335 at 50aa2f6, finding 1). `notice_attempt`: the runner's
-- identity of the newest registration it sends of the bound continuation, written before it is sent - a new one by
-- the hand-over and by a registration once more without the mark, the same one by a registration marked `again` -
-- and named by the guest in its refusal; only a refusal that names it, or names none, marks `refused_at`, so the
-- refusal of an earlier registration never settles one the guest created anew (Review 2 of #2335 at 25f020d,
-- finding 3); cleared with the binding. The partial index
-- `platform_prompt_notice` holds only bound rows, so the daemon's read of them (`agent_runner.notices.delivery.bound`,
-- the oldest first, bounded) stays small. The columns hold IDs, a count and a time, no content; the task wipe removes
-- the row with the session. Additive: older code ignores them.
ALTER TABLE runner.platform_prompt ADD COLUMN refused_at timestamptz;
ALTER TABLE runner.platform_prompt ADD COLUMN notice_id uuid;
ALTER TABLE runner.platform_prompt ADD COLUMN notice_covers uuid[];
ALTER TABLE runner.platform_prompt ADD COLUMN notice_turn integer;
ALTER TABLE runner.platform_prompt ADD COLUMN notice_not_before timestamptz;
ALTER TABLE runner.platform_prompt ADD COLUMN notice_registered_vm text;
ALTER TABLE runner.platform_prompt ADD COLUMN notice_attempt uuid;
CREATE INDEX platform_prompt_notice ON runner.platform_prompt (created_at, prompt_id) WHERE notice_id IS NOT NULL;
