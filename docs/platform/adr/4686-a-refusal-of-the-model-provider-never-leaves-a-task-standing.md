# ADR-4686: A refusal of the model provider never leaves a task standing

Status: Proposed (2026-12-31).
Amends [ADR-4581](4581-a-task-works-while-anything-of-it-works.md) (section 3: the hub continues a refused turn that no runner continues).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76) (a device decides nothing), [E-66](../KONZEPT.md#e-66) (the hub deletes nothing), [E-89](../KONZEPT.md#e-89) (the runner version)
- Deviates from DESIGN.md: no
- Summary: The hub decides when and how often a turn the model provider refused is continued, and spreads the continuations so that many tasks do not start at the same moment.
  The runner carries the schedule out, and the hub continues itself every main session that no runner continues.
  A refused login gives one notification to the person who can renew it, and the tasks that wait for it go on once it is renewed.
  There is no feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A refusal of the provider (HTTP 429, an overload, a server error) reaches all sessions of an account at the same moment.
  Without a spread their continuations also start at the same moment and are refused together again.
- An overload or a server error can last longer than the 13 minutes three attempts cover.
- The runner's note of a refused turn lives on one device; without it nothing continues the turn.
- No wait helps a turn whose login the provider refused: it needs a renewed login or another access.
- One refused login stops every task that uses it, and a notification per task says the same thing many times.

## Decision

### 1. One schedule, decided by the hub

- `agent_hub.models.refusals` names per attempt the wait after the refusal and the seconds the sessions are spread over: 10 to 70 seconds, 3 to 6 minutes, 10 to 20 minutes, then every 15 to 30 minutes.
- A session's place in the spread follows from its ID and the time of the refusal, so it is the same after a restart.
- The spread is added after the latest of the wait, the provider's `Retry-After` and the end the access order names.
- The platform goes on for 8 days after a rate limit, the longest limit of a subscription, and for 1 day after an overload or a server error.
- A continued turn that ran 15 minutes had answers again: the next refusal starts the count anew.
- After a rate limit the sessions of a device on one access share one answer instead of asking one by one.
  One continuation is waited for 60 seconds, a refusal holds the others for 5 minutes, the time a rate limit defers an access for new placements, and one that goes on frees them, spread over a minute.
  A refusal holds a session at most 15 minutes past its own time, and a person's prompt is never held.
- The main sessions whose wait for an access ended at the same moment follow the same rule.
- The device state carries the schedule (`model_fallback.retry`, `api` 6), and `agent_runner.model.retry` follows it for main sessions and subagents.

### 2. The hub continues what no runner continues

- The job `models.refusal_wake` (`agent_hub.sessions.model_wake`, every 15 seconds) reads the `idle` tasks whose reason is a rate limit, an overload or a server error.
  With no such task and none due, a pass is two reads of partial indexes and no write.
- It continues the newest main session once 30 seconds passed after the stop and after the time the runner named.
- It leaves out a session that waits for an access, that the urgency rule holds, or that a person stopped or interrupted.
- It needs no working mode and no setting of the workgroup, and it leaves a task in the working mode `coordinator` to its mode.
- It never starts a continuation before the known end of a limit of the session's access, also when that limit is seen only once the continuation is due.
- Of several sessions on one access the device gets one continuation per listing.
- The refusals since the last answered turn or the last turn a person started are one chain, and its length is the attempt of the schedule.
- The first continuation of the hub waits as the third of the runner, which had its tries before.
- Each stop is decided once: a row `planned` or `exhausted` in the append-only table `hub.model_wake`, unique per stop.
- `exhausted` ends the chain at its bound: the task keeps the class of the refusal as its reason and the attention record `blocked/model_refused`.
- Every step is audited as `session.model_wake` with its reason.
- The continuation reaches the device as a notice of the kind `supervision`, which an older runner hands as well; a second report of its delivery writes nothing.

### 3. A refused login

- The session goes on once its access may work again: the hub ordered another access after the stop, or the login of the access was written after it, and no `blocked` limit holds it.
- The rules that choose an access stay those of `agent_hub.models.access`.
- The notification worker looks at the waiting tasks after every change of an access, so a renewed login continues them without waiting for a job.
  The job `models.refused_logins` (every 300 seconds) is the safety net.
- The hub continues such a session 330 seconds after the stop at the earliest, because the runner tries a renewed login itself within 300 seconds.
- The person who can renew the login gets one notification `subscription.attention` with the cause `provider_refused`, however many tasks wait for it: the owner of the subscription, or the admins of the organization that owns it.
- The notification goes out when the hub counts the access as `blocked`, or with the first look of the job 330 seconds after the stop when the login is still the refused one.
- None is written while one is unread or was written since the login was last stored.
- An access without a subscription record, such as an API key, gives one notification per workgroup to the owner of the task.

## Alternatives not taken

- A schedule in the runner: the retry policy is a decision, and a device decides nothing.
- A new kind of notice: an older runner would refuse it.
- A random spread: a restart would draw another time.

## Bounds

- The job reads at most 100 tasks per pass from the partial index `task_model_stopped`, and decides each stop in a transaction of its own.
- The listing of the device's notices reads its live sessions by lookups per session.
- A runner before ADR-4581 reports no reason for the stop, so the hub cannot recognise it and shows a plain `idle`.
- A subagent is continued by its runner alone; when the runner gives up or its login is refused, its turn ends and its parent is told.
- A runner shares an answer only among its own sessions, so each device asks for itself.
- An access without a key, such as an API key, shares no answer.
