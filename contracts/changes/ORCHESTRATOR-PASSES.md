# ORCHESTRATOR-PASSES – the platform starts the passes of the hosted orchestrator

ADR-2807; hub modules `agent_hub.orchestration.passes`, `events`, `delivery` and `jobs`, tool module `agent_platform.missionclaim`.
A pass is one platform prompt to the session of the user's hosted orchestrator, ordered without a prompt of the user.

## When
- By schedule: 10 minutes after the start of the last pass while a watched task works, else 25 minutes.
- At once when a watched task goes idle, asks, fails or stops: `hub.orchestrator_watch` keeps the newest event of each task, written with the task's attention record.
- Events of the time between two looks (15 seconds) and events during a pass go into one next pass; none is lost.
- An event of a task another orchestrator leads starts no pass; the next pass names it as one to report only.
- A task whose workgroup the user reads no more counts, wakes and is named nowhere, also in a pass ordered before, and no new event of it is recorded; only the user's own access counts, not a support release.
- One look reads the user's newest 500 open events, and a pass names at most 100, those of the user's own work first.
- The schedule lies in `hub.orchestrator_passes`, one row per user, and in no session.

## Who
- Every user with a hosted orchestrator who watches at least one task (`mission watch add`), until the user pauses the passes.
- Without a watched task neither the schedule nor an event starts a pass, and an open one is cancelled (`no_watched_task`): an orchestrator that was only created, as by opening its page, costs nothing.
- Only the holder of the claim: an ordered pass takes or renews the claim for `hosted` for 45 minutes, a working session renews it, and nothing is ordered while another orchestrator holds it.
- After a pause a session that still works on a pass keeps and renews the claim until it rests, so no other orchestrator runs passes next to it.
- An open pass is cancelled when its claim expires or another one holds it; its events are open again.

## The prompt
- A notice of the kind `monitor` (`GET /v1/device/notices`), so every runner hands it; it has its own `prompt_id` and covers its own `pass_id`.
- Fixed text of the platform with task IDs and event kinds only; no title, no text of a task, of GitHub or of a log.
- A suspended session whose VM lost the orchestrator tool gets no pass until something else resumes it; the state then names `claim_missing`, and its events stay open.
- What keeps the session from a turn (used-up credit, the model quota, the urgency rule) keeps an ordered pass back too.
- A pass is delivered by its report or, when that report is lost, by the transition with which the session begins the turn, while the pass is still open: it names the prompt (`platform_prompt_id`).
- A pass cancelled before that transition arrives is not delivered by it: its claim expired, was released or went to another orchestrator, the user paused or watches no task any more, or the task was closed or its session stopped.
- Neither is one whose transition the hub refused, when the session no longer works at the device's next report or a later transition of it was refused in the same push, nor one of an older runner, which names no prompt.
- The events of such a pass are open again once it is cancelled and may be named twice; none is lost.
- A session that goes on with a pass after a pause for the model quota first runs `mission claim take`: it takes a free claim, and the session ends the pass without a further write when another orchestrator holds the claim.
- That is a rule of the prompt and of the session's topic; the hub does not enforce it (ADR-2807 section 6).
- A session that ended is placed again for it as for a monitor notice (`monitor.orchestrator`), at most 3 times an hour, never after a person stopped it.

## Routes (`user`)
- `GET /v1/me/orchestration/passes` answers `{state, reason, until, next_at, holder, paused_at, interval_seconds, events, open, last}`; audit `read.me.orchestration_passes`.
- `POST /v1/me/orchestration/passes` takes `{action: pause|resume}` and answers the same; `409 conflict` (`no_orchestrator`) without a hosted orchestrator.
- `state` is `none`, `paused`, `held`, `stopped`, `waiting`, `running`, `ordered` or `scheduled`.
- `stopped` names the reason (`no_watched_task`, `model_quota_exhausted`, `urgency_hold`, `credit_exhausted`, `budget_exceeded`, `stopped_by_person`, `task_closed`) and, where one is known, its end and the next pass.
- The agent of an ordinary session is refused both (`403 mode_needs_instruction`).

## Audit
- `orchestration.pass {step: ordered|delivered|cancelled|paused|resumed, pass_id, cause, events, led, session_id, reason}`; the claim of a pass is audited `orchestration.claim`.

## Runner
- The Telegram mirror sends the fixed answer `Nothing new in this pass.` to no chat; every other text goes out as before.
- Device state: `platform_prompt_reports: true` - this hub reads `platform_prompt_id` of a `session_transition`; a hub of this change always sends it.
- Outbox `session_transition`: optional `platform_prompt_id`, only with the state `working` and the reason `platform_prompt`, only to a hub that sends `platform_prompt_reports`; a `resync` of such a refused transition keeps it only while the session is still `working`, and only for the last refused one of the session in a push.
- Before that `resync` the runner reads the device state again and leaves the field out when the hub does not send `platform_prompt_reports` or does not answer, so a hub rolled back to an older release takes the full state.
- Roll-out: hub first; a runner names no prompt to an older hub, and an older runner names none to this one, so both keep the report alone.
- Fixtures: `valid/working-platform-prompt.json`, `valid/resync-platform-prompt.json`, `invalid/platform-prompt-on-idle.json`.

## Tool
- `mission passes show|pause|resume`.
