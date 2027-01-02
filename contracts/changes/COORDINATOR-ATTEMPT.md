# COORDINATOR-ATTEMPT – a refusal of a prompt with the coordinator's jobs names the registration it refuses

ADR-027 section 3.
Additive.
Pull request #4786; decision: [ADR-3486](../../docs/platform/adr/3486-every-pull-request-of-a-task-is-driven-in-parallel.md), Consequences.
It extends `WORK-THROUGH-HANDOVER.md`; everything it says of a continuation holds.

## Guest: change `COORDINATOR-ATTEMPT`

- `POST /v1/sessions/{id}/prompts` takes `attempt` also without `turn` (`guest/session-prompts.request.json`).
  A guest without the change answers such a registration `400 request_invalid`.
- The rest is as for a continuation: the row keeps the attempt of the newest registration it took and names it in its `prompt_accepted` and `prompt_refused` (`guest/journal/record.json`).
  A registration with an older attempt is `409 state_conflict` and creates nothing.
- A registration without `turn` and without `attempt` changes nothing of what is kept.

## Runner

- Every registration of a prompt with jobs of the coordinator gets an attempt later than the one before, bound in the transaction right before it is sent (`runner.platform_prompt.notice_attempt`, `agent_runner.notices.delivery._keeping`).
  It is named only to a guest with the change (`guest_features.JOBS_ATTEMPT`).
- While an attempt is bound, only a refusal that names it marks the prompt refused (`agent_runner.credentials.acting.prompt_refused`).
  So the refusal of an earlier registration that the runner reads after the prompt was registered again releases none of its jobs.
- When the guest refuses the registration itself, the attempt bound before it is bound again, since the guest took nothing of this one.
  A refusal of that earlier attempt read in the meantime is stored with it (`agent_runner.credentials.acting.RETRIES`, raise file `runner_raises/PR-5236.json` of both packages), so its jobs are handed at once.
  When only the reply to the commit that stored the guest's answer was lost, the runner stores it once more, and a refusal the row carries by then stays (#5700).
- Limit: when the answers to two registrations are lost and the third is `409 id_conflict`, the guest holds the first attempt while the second stays bound.
  The refusal of the first then releases no job, so the jobs wait for the acceptance or for `PENDING_S` (15 minutes) of the session's rest.
- Once the refusal was read, the guest holds nothing of the prompt (#5229).
  The next registration therefore keeps all its jobs until its answer, also those that are new in it.
  When the guest refuses that one itself, whatever its code, no job of the prompt waits.
- Exception: a refusal without a bound attempt does not prove that the guest holds nothing.
  When the guest answers the next registration `409 id_conflict` or `409 state_conflict`, it may hold or have accepted another one, so the jobs wait.
  No refusal without an attempt counts then, whether it was read before that registration, while it was under way or after it: the attempt of that registration stays bound, which the guest never names.
  The wait ends with the acceptance or after `PENDING_S` (15 minutes) of the session's rest.
- The runner version rises by the raise files `runner_raises/PR-4786.json`, `runner_raises/PR-5229.json`, `runner_raises/PR-5521.json`, `runner_raises/PR-5599.json` and `runner_raises/PR-5700.json` of both packages (kind `rule`); the minimum runner version stays.

## Compatibility

- Old runner, new guest: it names no attempt for such a prompt, and the guest behaves as before.
- New runner, old guest: the first registration binds no attempt, so its refusal counts as before; so does the first one after such a refusal was read.
  A later one binds an attempt that guest never names, so no refusal of the prompt counts any more, and its jobs are handed again after `PENDING_S` (15 minutes) of the session's rest at the latest.
- Hub: unchanged.
