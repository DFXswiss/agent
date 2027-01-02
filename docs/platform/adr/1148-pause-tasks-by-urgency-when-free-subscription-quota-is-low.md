# ADR-1148: Pause tasks by urgency when the free subscription quota of their organization is low

Status: Accepted (2026-12-14, a rule of the owner).
Amended by [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) §6 (2026-12-19): while `open_pull_guard` is on, a main session of a task working on an open pull request that waits for no person is never held (release cause `open_pull`).
Amended on 2026-12-21 (section "Amendment of 2026-12-21" below): the figure counts only the further subscriptions whose owner's records a device of the organization's live main sessions opens.
Amended by [ADR-538](538-a-runner-is-only-hardware.md) section 5a (2026-12-27, pull request #3401): §1 and §2 - a token file is no subscription any more, so the figure counts none and no session is held for one on a token file.
Amended on 2026-12-27 (section "Amendment of 2026-12-27: one rule for both agent programs"): the subscriptions of the second agent program make a figure of their own part, and its sessions are held and released by it.
Amends [ADR-081](081-model-access-fallback-and-dfx-access-on-own-hardware.md) §4 point 3 (a main session may wait while an access is usable), [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6 (one more reason and trigger of a wait), [ADR-076](076-situation-view-and-attention-categories.md) §2 (one more attention reason) and [ADR-640](640-business-agent.md) §2.4.

- [KONZEPT](../KONZEPT.md): [E-41](../KONZEPT.md#e-41), [E-66](../KONZEPT.md#e-66), [E-70](../KONZEPT.md#e-70), [E-73](../KONZEPT.md#e-73), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78)
- Deviates from DESIGN.md: no
- Summary: while the net free figure of the subscriptions an organization's sessions may use is below the threshold of a task's urgency (`low` 10 %, `normal` 6 %, `high` 3 %, `urgent` never), the hub holds that task's main session on the organization's subscriptions with a wait of its access order, and releases it by itself once the figure is back at the threshold, after 15 minutes at least.
  The figure is the one of "My subscriptions", computed for the organization in the same module; the device carries out an ordinary wait and decides nothing.
  The rule is behind the feature switch `urgency_quota_pause`.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A task has an urgency (`hub.task.urgency`: `low`, `normal`, `high`, `urgent`; not null, `normal` by default, [ADR-107](107-captured-tasks.md)).
  So every task has one.
- The owner's rule: sessions of tasks pause by the task's urgency when the hub's net free figure of the subscriptions the task's organization may use falls below a threshold, and continue by themselves when it is back above.
  `low` pauses below 10 %, `normal` below 6 %, `high` below 3 %, and `urgent` never pauses by this rule.
- The figure "net free" exists once: `agent_hub.subscriptions.summary` computes it for `GET /v1/me/subscriptions/summary`, and the choice of a session's subscription ranks by the same `account_free` (ADR-818 §3 and §4).
  That figure is per viewer: the viewer's own records (the primary one included) and the further subscriptions of other owners the viewer's sessions may use (`shared_rows` over `usable_by`).
- The subscriptions the sessions of one organization may use are fixed in one place of the code (until 2026-12-27 in two).
  The further subscriptions: the one rule `agent_hub.subscriptions.shared.released_in` over the use mirror `hub.subscription_use` (ADR-090 §3, ADR-788 §1), with the operator's pool only for a granted organization.
  The second were the token files of a granted organization (ADR-081 §6), which ended on 2026-12-27.
  `agent_hub.models.access._shared` reads exactly the first as the candidates of a session.
- The hub decides the access of every session and sends it as an order; a main session whose order waits is suspended by the runner, holds every prompt and is continued with a sentence once the order names an access without a wait (ADR-818 §5 to §7, `agent_runner.model.fallback`, `agent_runner.billing.pause.deferred`).
  The periodic job `models.access_review` looks every 60 s at every live session on a subscription of the organization (`agent_hub.models.occasions.review`); since #5736 (2027-01-02) at one of each group of resting subagents without a wait, which this rule holds in no case.

## Decision

### 1. The figure

1. The figure of an organization is the headline "net free" of the category `workspace` (ADR-091 §3, `summary.totals`) over the rows of the subscriptions its sessions may use.
   These are the further subscriptions `released_in` names for it, as `summary.shared_rows` builds their rows.
   These are also the subscriptions of the second agent program, released by the same rule, while a device opens them (`shared.Release.needs`, the amendment of 2026-12-27).
   While the verified platform log grants it the operator's subscriptions, these include the further subscriptions with `use: pool` (until 2026-12-27 also the token files).
   No own subscription of a member counts: it serves only its owner's sessions.
2. `agent_hub.subscriptions.summary` computes it, beside the figure per viewer, in one place: `org_rows` gives the rows, `org_figure` the headline of a variant.
   No other module computes a figure: only the job `urgency.sweep` calls `org_rows` and `org_figure`, through `urgency.rule.org_figures` and its memo of one pass of the job, `urgency.rule.Figures` (`urgency.store.live_figures`).
   A decision computes none: it reads the kept figure through `urgency.rule.Kept` (point 4).
   The job `subscriptions.overview` reads the same rows (`urgency.rule.org_rows`, `variant_rows`) only for the time at which a kept figure reaches the threshold of `low` again, never for a figure ([ADR-4570](4570-keep-the-figures-a-small-view-shows.md)).
   The task page, "My subscriptions" and the agent tool read the figure the hub stored from them (`hub.urgency_figure`, §6 point 5) and compute none.
3. The variant is the one the choice of the subscription uses for the session (`access._figure` with the model family of `Reader.model`, ADR-091 §3a): the second variant of the summary for a session whose model belongs to the family that variant counts, else `general`.
   For a session of the second agent program it is the variant of that program's family (`openai`), the figure over the subscriptions of that program alone.
   The session draws on that quota, so the rule protects what the session uses.
4. A decision computes no figure (ADR-1191 §4): it reads the figure the job `urgency.sweep` keeps in `hub.urgency_figure` (§6 point 5), the row of the session's variant, one indexed read per organization and pass (`urgency.rule.Kept`).
   So the figure a decision judges by is up to about a minute old (one pass of the job), with the time of its oldest reading (`measured_at` of the headline); the thresholds and the minimum hold of §3 stay as they are, and the minimum hold is the hysteresis also against that age.
   A kept figure computed five minutes ago or earlier (`urgency.rule.STALE`, five missed passes of the job), a missing row and a null figure are no figure (fail open, §3 point 5): nothing is held by it, and an open hold ends with the cause `no_figure`.
   Right after the switch is turned on, and for an organization whose first live session on its subscriptions just started, there is no row until the job's next pass: nothing is held until then.
5. The figure is one per organization, whatever device a session runs on: the job computes it with the verified platform state.
6. A request or job that decides for several sessions reads each organization's kept figure once (`access.Pass`, made by `access.platform_once` and shared by `decide_again`, the periodic review and `occasions.read`), however many of its sessions the pass decides for, and the verified platform state once where a decision needs it (a platform device, the notice of an outage).

### 2. Which sessions it holds

1. The main session (depth 0) of a task whose walk gives it an access of the organization's subscriptions (source `shared`; until 2026-12-27 also `file`) without a wait.
2. Not a subagent session: the runner never pauses one (ADR-081 §4 point 4); a running child ends its turn, its result waits for its held parent like every other prompt, and a held parent requests no new child.
3. Not a session on the owner's own subscription or API key, also in the relay form of ADR-1027, and not one on DFX access (credit pays it, ADR-062 §6): none of them draws on the organization's subscriptions.
   A session on the organization's subscription is held in the relay form too: the form changes who opens the record, not whose quota the session draws on.
4. Not the hosted orchestrator (ADR-320), by the owner's decision: it is the person's control channel, through which a held task's urgency is raised.
   The hub knows it by the organization that serves it (`access.pool_org`) or by its effective rights profile `orchestrator`.
5. Not a session on a runner that does not carry out access orders (ADR-818 §7): nothing could hold it.
6. Not a task of urgency `urgent`.
7. The hold never moves a session to another access: a held session waits on the subscription the walk gave it, and never crosses to DFX access because of the hold.

### 3. When it holds and when it releases

1. A session of §2 is held when the figure of §1 is strictly below the threshold of its task's urgency: `low` 10 %, `normal` 6 %, `high` 3 % (`agent_hub.urgency.rule.THRESHOLDS`).
2. A held session is released once the figure is at the threshold of the task's current urgency or above and the hold has lasted at least `HOLD_MIN` (15 minutes), with the cause `figure`.
   The threshold is the owner's literal one; the minimum hold stops a figure that moves around the threshold from pausing and continuing a session more often than every 15 minutes.
   The owner decided the 15 minutes of the minimum hold and of the next look (§4 point 2).
3. It is released at once, whatever the minimum hold, in these cases:
   - in the decision made for a change of its task's urgency (the trigger `urgency` of §4 point 3), when that change raised the urgency above the one before it and the figure is at the threshold of the new urgency or above (cause `urgency`);
   - its task's urgency is `urgent`, at any decision (cause `urgency`): the hold ends without a figure being read, because a task that is `urgent` is never held;
   - the organization has no figure (cause `no_figure`);
   - the switch is off (cause `switch_off`): the job `urgency.sweep` ends every open hold of a live session within 60 s and decides again for its session, and a decision after the answer that meets an order still held ends its hold (§4 point 4, §9 point 2);
   - the session is no longer one of §2 point 1 for any reason - the walk gives it another access than the organization's subscriptions or none, or it is a hosted orchestrator, a subagent or on a runner that does not carry out orders (cause `access`);
   - the walk gives it a wait of its own, a used-up access of ADR-081 §4 point 3 (cause `quota_wait`).
4. The immediate release of a raise belongs to the change of the urgency itself: only the decision made for that change knows the urgency before it (`previous` of the extension point `agent_hub.tasks.fields.TASK_AFTER`, carried as `raised_from` through `access.decide_again` to `agent_hub.urgency.rule.judge`).
   Every other decision - the placement, a decision made again for another trigger, the periodic review - ends a hold by the figure only after the minimum hold, at the threshold of the task's current urgency (cause `figure`), whatever urgency the session was held at.
   A raise to an urgency whose threshold the figure is still below leaves the hold as it is: the row keeps the urgency and the threshold it was held at, and the hold ends by the figure after the minimum hold, or by a later raise whose threshold the figure reaches.
   A figure that reaches the new threshold only after the raise does not end the hold before the minimum hold: nobody changed the urgency then, and the minimum hold stops the flapping of point 2.
   A lowered urgency ends no hold; the figure must then reach the higher threshold of the lower urgency, after the minimum hold.
   An urgency lowered and raised back is a raise in its second change: the hold ends at once when the figure reaches the threshold of the urgency it was raised to.
   Whatever the row keeps, the task page and the agent tool name the task's current urgency and its threshold (§7 point 2), the one that decides the release; the urgency and the threshold the session was held at stay in the row and in the audit `session.urgency_held`.
5. **Without a figure the rule holds nothing (fail open).**
   No figure means no subscription of the organization has a reading with a figure (`org_figure` is None), or the job has kept none for the organization within five minutes (§1 point 4), and a measurement gap must never stop the platform.
   The pauses of ADR-081 still act at the real exhaustion of a subscription.
   A subscription that is not measured or does not verify is in no figure (ADR-091 §3, `summary._part`), so it cannot lower the figure by accident.

### 4. The decision point

1. The rule is part of the hub's decision of a session's access (`agent_hub.models.access`): after the walk gives its order, `agent_hub.urgency.rule.judge` lays the hold over it.
   A held order keeps the access the walk gave (kind, source, key), with the wait `{until, dfx_choice: false}` and the reason `urgency_hold`.
2. `until` of a held order is the time of the hub's next look, not a release: `access.recheck(now, HOLD_NEXT, waiting)` with `HOLD_NEXT` 15 minutes, which keeps its time while it lies ahead, as for an access the device cannot open.
   No client shows it as a time the task continues.
3. The rule is evaluated whenever the hub decides the access: at the placement of a main session, at every decision made again (ADR-818 §6), and within 60 s by `models.access_review` for every live session on a subscription of the organization.
   It is evaluated at once when a task's urgency changes while the switch is on: the trigger `urgency`, from `PUT /v1/tasks/{task}/fields` through the step after a change of the task's fields (`agent_hub.urgency.task_fields`, extension point `agent_hub.tasks.fields.TASK_AFTER`), for the task's live main sessions placed on a device.
   The extension point names the changed fields' values before the request (`previous`); for a raise these decisions carry the urgency before it (`raised_from`), the only way to the immediate release of §3 point 3.
   The decision runs right after the answer, not inside the request (ADR-1191 §4, "accept and return"; a decision walks each session's accesses, and a task with several live sessions would hold the request beyond 100 ms).
   It runs on the hub's single notification thread, in memory, after the work queued before it (measured on the head `50c652aa`/`2195c03f`: about 77 to 104 ms median for five sessions, §7 point 7; the current head is not measured, the job `timing` of `platform-runner` measures it).
   It can be lost: a failure there is only logged, a restart of the hub between the commit and the run drops it, and before the hub has bound the worker's context it is dropped.
   The change of the urgency still takes effect then, through the periodic review (`models.access_review`, every 60 s), which judges every held session at its task's current urgency.
   A raise to `urgent` ends the hold at its next pass (cause `urgency`); any other raise ends it by the figure once the hold lasted the minimum hold (cause `figure`); a lowering takes effect at the next decision.
   Only the immediate release of a raise by the figure (§3 point 3) needs the lost decision.
   The step records the signal `urgency.changed` (the task, and the urgency before a raise or `none`) on the request's effects, which the route sends after its commit; `agent_hub.urgency.signals` queues the decision on the notification worker, which reads the task's live main sessions then, checks the switch again and decides in a transaction of its own.
   After its commit the worker sends the decision's frames and hints and publishes the notification `model.switched` of a move to another access (`notifications.rules.publish_rows`), as every other caller of `access.decide_again` does after its commit.
   The periodic review judges the same without a lock first (`access.changes`) and decides only for a session whose order or hold would change.
   It never carries `raised_from`: a review that runs between the request's commit and the worker's decision ends a hold only by the figure after the minimum hold (cause `figure`), and the immediate release of a raise stays the worker's decision (cause `urgency`).
4. **Where a hold begins and ends (rule E-87, ADR-1191 §4 and §6).**
   A hold begins and ends only in a decision made after every answer: the notification worker of point 3, the periodic review (`models.access_review`) and the job `urgency.sweep`; they call `access.decide_again` with `after_answer`.
   Every other decision - inside a request, a device call, a placement or a call of the agent tool, and every caller that does not name the mode - only reads the rule (`access.decide` without `after_answer`, the default).
   Such a decision keeps an open hold that stands, with its held order, as every decision does, and writes nothing of the rule.
   Where its verdict would begin a hold, it gives the walk's order without the hold; where it would end one, it keeps the held order as it is.
   In both cases it records the signal `urgency.changed` of the session's task once on the request's effects (`urgency.signals.after_answer`, one entry in memory, no statement), and the worker of point 3 decides the task's live main sessions again right after the answer, where the hold begins or ends with its row, audit, frame and notification.
   So `PUT /v1/me/settings`, `PUT /v1/tasks/{task}/model`, a credential store, `POST /v1/device/outbox`, a consent and a placement write no row, audit or frame of the rule; in the steady case they record no signal either.
   With the switch off such a decision reads nothing of the rule, also for an order still carrying the reason `urgency_hold`: it stays as it is, and the job ends its hold (§9 point 2).
   The default is the reading mode, so a caller added later cannot write a hold inside a request by forgetting the mode.
   The consequence: between a decision inside a request and the worker's decision, a session that should be held can run for a moment, and one that should be released stays held for a moment.
   If the signal is lost (a failure of the worker, a restart of the hub, a worker without context), the periodic review covers both within 60 s: it looks at every live session whose order is on the organization's subscriptions, held or not (`occasions._DUE`).
   A placement on a device that does not obey the orders is never held anyway (§2 point 5).
5. The decision is recorded like every decision (`hub.session_access`, `hub.access_decision` with the reason `urgency_hold`, the log line `access.chosen`).

### 5. How the hold reaches the device, and what waits

1. The device gets an ordinary access order with a wait (`sessions[].access` of `GET /v1/device/state`) and carries it out as every wait (`agent_runner.model.fallback`, `agent_runner.model.ordered`, `agent_runner.billing.pause.deferred`).
   A running turn is interrupted, the session is suspended, and every prompt and wake that arrives meanwhile stays pending.
   A new main session of a held task starts on the ordered access and keeps its first prompt back.
2. When the hub releases the hold, the order names the access without a wait; an interrupted session is resumed and gets the continuation sentence of an available access, an idle one stays suspended until its next prompt, which is then delivered.
   By the owner's decision the rule has no continuation sentence of its own: the device stays as it is (§10 point 2).
3. No code of the device changes, and no device decides anything: no threshold, no figure and no urgency reach it (rule E-76, ADR-820).
   `tests/platform/test_runner_decisions.py` needs no new entry.
4. **Credit first** (ADR-081 §4 point 6): a session held for credit and by this rule is continued only when neither holds (`billing.pause.credit_holds`), and the hub shows the credit reason first (§7).

### 6. What the hub keeps

1. `hub.urgency_hold` (hub migration `20261214121724_urgency_hold`), one row per hold of a session: `id`, `session_id`, `task_id`, `org_id` (plain IDs, no foreign key), `urgency` (`low`, `normal`, `high`), `threshold` (percent), `variant`, `free_percent` and `measured_at` of the figure at the hold, and `held_at`.
   At its end the row gets `released_at`, `release_cause` and `release_percent` (the figure at the end, null where the hub read none).
   At most one open row per session (the unique index `urgency_hold_open` over `session_id` where `released_at` is null).
2. The release causes are those of §3: `figure`, `urgency`, `no_figure`, `switch_off`, `access` (every way the session leaves the rule's scope of §2), `quota_wait`, `ended` (the session ended) and, since [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) §6, `open_pull` (the task works on an open pull request waiting for no person, with `open_pull_guard` on).
3. The rows are never deleted (rule E-66): the writer may select, insert and set the end of a row.
   The job `urgency.sweep` ends the open holds of sessions that ended every 60 s (cause `ended`, no figure), whatever the switch says.
   It ends each hold with one `UPDATE ... RETURNING` and audits and counts only the holds it ended itself: a hold the periodic review released in between is neither audited nor counted again.
   It reads the open holds without a lock and ends the holds of one task in a short transaction of their own (`urgency.store.end_ended`, `end_task`), so it holds a task row and the lock of the audit chain only for one task at a time (ADR-1191 §3); a task that fails is logged and stops no other.
4. The hub writes and ends a hold in the transaction that records the order, under the task's row lock (`access.decide`), and before it writes the wait of the session and refreshes the task's attention record, so that record reads the hold as it is now.
   A placement takes the task row its caller already holds.
5. `hub.urgency_figure` (hub migration `20261215092422_urgency_figure`) keeps the figure the decisions of §4 and the reads of §7 read, so no request computes it (ADR-1191 section 4: a figure the hub keeps up to date instead of computing it per request).
   It has one row per organization and variant: `org_id`, `variant`, `free_percent` and `measured_at` (both null when the organization has no figure) and `computed_at`, the time the hub computed it.
   Only the job `urgency.sweep` writes it, every 60 s while the switch is on, with the one computation of §1 (`org_rows`, `org_figure`).
   It keeps every variant of every organization with a live main session whose current order is on the organization's subscriptions (the sessions the rule may hold) or with an open hold of a live session (`urgency.store.LIVE_ORGS`, over the live sessions and their current orders, as the due query of the periodic review).
   A decision never writes it: a row shared by every task of the organization, written in the decision's transaction, would be locked on either side of the lock of the audit chain.
   A decision whose first write is the hold would lock it before the audit chain, one that audited first (a change of the task's model, a consent, a credential store, a pass after its first audit) after it, and two such decisions in one organization would deadlock.
   The decision writes only rows of its session (the hold, under the task's row lock, and the audit), the order every writer of a session keeps; the job writes in a transaction of its own that takes no task row and no lock of the audit chain.
   The job computes all of them first, in a transaction that locks nothing, and then stores them in one short upsert, so nothing waits for the rest of the pass (ADR-1191 §3).
   A computation older than the stored one changes nothing.
   The decisions and the reads take a row only when it was computed within `urgency.rule.STALE` (five minutes); an older one - also the figure of an earlier period of holds, kept while the organization had live sessions on its subscriptions and left when it had none - is no figure, so no reader and no decision ever uses a figure more than five minutes old.
   The rows are never deleted (rule E-66): the writer may select, insert and overwrite a row with a newer computation; the figure a hold began and ended at stays in `hub.urgency_hold` and its audit.

### 7. Visible

1. **Attention**: a held task is `blocked/urgency_hold` (ADR-076), its state word `paused`, its situation `paused` ("No agent", continues by itself), its next action `urgency` (raise the urgency), with the session as its ref, and the record carries no `wait_until`.
   While its organization's credit is used up it is `needs_decision/credit_empty` instead (credit first).
   This is rule 2a a of `agent_hub.attention.derive`, for a live main session with an open hold, and it comes before the quota wait of rule 2a b.
   The session of a held order carries the hub's `wait_until` and the runner's `model_quota_exhausted`, and a wait of its own ends the hold (`quota_wait`), so a quota wait that is shown is never the hold's.
   The hold is read for the record only while the switch is on.
   An open question of the task (ADR-076 rule 3a) is shown above `blocked/urgency_hold` as above a quota wait, while `needs_decision/credit_empty` of a held task stays above the question (`derive.BEFORE_ANSWER`).
   A change to the record is an occasion of ADR-076 §5 like every `blocked` record.
   By the owner's decision that existing notification of the attention record stays, and the rule has no notification of its own.
2. **Task page**: `GET /v1/tasks/{task}` names the open hold of a live session of the task (`urgency_hold`: the session, the task's current urgency and its threshold, the variant, since when, and the organization's stored figure in that variant `{free_percent, measured_at}`, null without one).
   The figure is the one of §6 point 5, computed by every pass of `urgency.sweep`: the one the rule judges by, at most about a minute old, null without one and when older than five minutes; `measured_at` stays the time of its oldest reading.
   The urgency and the threshold are those that decide the release (§3 points 2 and 4), also after the urgency was lowered or raised during the hold; the ones the session was held at stay in the row and the audit only, and a task that is `urgent` now names no hold (the next decision ends it).
   The page shows one line beside the line of a model switch: paused by its urgency, the figure now, the threshold of the current urgency, and that it continues by itself once the figure is at that threshold or above and the pause has lasted at least 15 minutes, at once with a higher urgency whose threshold the figure reaches, and always with `urgent`.
   The page reads the task again when the task or its main session changes state, when the task's urgency changes (the live `task` frame of `PUT /v1/tasks/{task}/fields`), when its attention record changes, and on every live `session` frame of its main session.
   Every hold that begins or ends sends that `session` frame and runs the derivation (§6 point 4, also when the session's wait stays as it is, `access._written`), so the line follows a raise that leaves the hold standing and a release of a session held while idle.
   The frame is the moment when the record does not change: an open question stays above the hold before and after, and a session held while idle stays `suspended`; its row and newest transition stay the same, so the web store counts the frames per session (`sessionFrames`).
   The line never says that the figure is below the threshold: a hold stands for its minimum time also at the threshold or above.
3. **"My subscriptions"**: `GET /v1/me/subscriptions/summary` names, per organization the caller is an active member of that holds at least one task now in the workgroups the caller reads, how many of those tasks the rule holds (live sessions with an open hold) and the figure of each variant as a plain number from 0 to 100, null without one (`urgency_holds`), with the thresholds.
   The workgroups are those of every task count of the start page (`agent_hub.attention.read.readable_workgroups`, the rule of `wg:read`; an organization admin reads only the workgroups granted to them), so the count names nothing of a workgroup the caller cannot read and matches the list it links to.
   An organization without such a held task is left out; the most held come first, then by organization ID.
   The figures are the kept ones of §6 point 5, every variant stored by every pass of `urgency.sweep`: at most about a minute old, null without one and when older than five minutes.
   The workgroups are read only for an organization with an open hold, and the counts and figures of all of them come from one statement.
   The task answer of point 2 is given only to a caller who reads the task (`task:read` on its workgroup).
   The page shows one line with the count per organization in the workgroups the person reads, each a link to that organization's start page with the tile "Paused" open (`/o/{org}?show=paused`, rule E-61: the list stays in its one place), and the thresholds; it shows no total over the organizations.
   The line names at most ten organizations (calm pages, ADR-796 C3); with more, "{n} more – show" below it opens the rest in place (a disclosure of `web/src/ui/calm/`), so each organization stands once on the page, and with none it says "none".
   Amended 2026-12-26 by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 12: the target with more than ten is one link "Show all {n}" to the list page of these organizations.
   The disclosure "{n} more – show" stays only until the pull request of this area.
   By the owner's decision every member of the organization sees its figure, also when it includes the operator's pool: it is one percentage per variant, with no subscription, name or count in it.
4. **Agent tool** (`agent_platform.urgencyhold`): `agent-platform task show` gives the hold with its sentence and the command that always lifts it, `agent-platform task edit --task <id> --urgency urgent`.
   `agent-platform subscriptions summary` gives per organization that holds a task in the workgroups the caller reads, named by its ID and in the hub's order, how many of those tasks are held, the figure of each variant and the thresholds.
   The attention texts name the reason.
   The tool computes nothing and prints nothing of a field the hub does not name.
5. A person lifts the hold of one task by raising its urgency to one whose threshold the figure reaches (§3 point 3); `urgent` always lifts it.
   Every text that names the raise says so with its condition: the task's line, the hint of the attention record (`attention.urgency.hint`) and the agent tool's sentences.
6. While the switch `urgency_quota_pause` is off (`src/agent_hub/features.json`), the hub holds nothing and names nothing new: `urgency_hold` and `urgency_holds` are absent from the answers, the attention record does not read a hold, the sweep computes no figure, and the textfile has no line of the rule.
7. The calls of this section and the calls that decide accesses are measured by `tests/platform/hub/urgency/test_timing.py` (marked `timing`, ADR-1191) at a volume like production's, each request on its own; the tables are in the text of pull request #1148, section "E-87 figures", measured back to back on one machine against the base's own code.
   Every figure of this point was measured on the head `50c652aa`/`2195c03f`; the current head of the pull request is not measured.
   The job `timing` of the workflow `platform-runner` measures it: it runs every test marked `timing`, this file included, one at a time (`-n 0`) on a runner of its own, its calls without the coverage tracer.
   Three later changes are not measured: an order held by the rule no longer asks for the outage of its organization (`access._outage`, §4), the summary counts the held tasks by the workgroup of the session instead of joining the task (`urgency.store.ORGS_HELD`), and the decision's reads of the rule below.
   All three take reads away from a decision or from the summary; how much they change the figures below is not known until that job has measured them.
   What the rule adds to a decision now, by the code: with the switch off nothing - no statement of the rule and no read of a rights profile (§9 point 2); only a decision after the answer reads and ends the open hold of an order still held.
   With the switch on and nothing near a hold (the steady case): no statement per session; per pass one statement for the open holds of all the sessions the pass decides for (`urgency.store.Holds` in `access.Pass`) and one read of the kept figure per organization (`urgency.rule.Kept`).
   The effective rights profile (`access._orchestrator`, `profiles.store.effective`, a recursive lookup) is read only for a session the rule would otherwise hold or keeps holding: its organization's kept figure exists, is fresh and is below the threshold of its task's urgency, or an open hold of it stands.
   A decision inside a request only reads the rule (§4 point 4): where a hold would begin or end it writes nothing of the rule and records one signal in memory per task.
   Only the decision after the answer writes the row and the audit of a hold that begins or ends (§6 point 4, §8) and changes the order.
   The figures below were measured before these changes.
   The reads of points 2 and 3 compute nothing and answer within 100 ms: `GET /v1/tasks/{task}` about 12 to 15 ms median (base 14 ms), the summary about 26 to 34 ms median against 17 to 24 ms on the base, the difference being the statement of the holds (`urgency.store.summary_holds`, about 10 ms).
   The attention derivation reads the open holds of all its tasks in one statement on the partial index of the open hold (`urgency.store.held_sessions`, under 1 ms).
   `PUT /v1/tasks/{task}/fields` answers without deciding (about 13 to 19 ms median, base 17 to 23 ms); the decision of §4 point 3 runs right after the answer, about 77 to 104 ms median for five sessions on that machine.
   The read of the kept figure per organization took under 1 ms; no figure is computed in a call, and the platform state is read only where a decision needed it before this rule (a platform device, the notice of an outage).
   A placement that holds took about 16 to 24 ms median against 15 to 17 ms on the base.
   In the test of the calls that decide for several live sessions of one owner, the readings flip the holds of all sessions, the worst case.
   Median of two rounds, head against base: `PUT /v1/me/settings` (15 sessions) 273 and 226 ms against 168 and 182 ms, `PUT /v1/tasks/{task}/model` (5 sessions) 78 and 106 ms against 58 and 63 ms.
   The credential store (`PUT /v1/subscriptions/{id}`, 15 sessions) 299 and 435 ms against 170 and 191 ms, the outbox push (`POST /v1/device/outbox`, 15 sessions) 207 and 421 ms against 166 and 137 ms.
   These four calls do not hold the bound on the base's own code either (the existing walk of each session's accesses); the rule makes them slower, by up to about 280 ms median in the worst case measured.
   The job's pass, no call (ADR-1191 §3), takes about 12 to 13 ms at that volume, its statement of the organizations to keep (`urgency.store.LIVE_ORGS`, over every session and its current order) about 8 to 9 ms.

### 8. Audit, log and monitoring

1. Audit (actor `hub`, with the task, the session as its target): `session.urgency_held` `{urgency, threshold, variant, free_percent}` and `session.urgency_released` `{cause, free_percent, held_seconds}`, the way the hub audits a move with `session.model_switched` (ADR-818 §6).
   The audit chain holds no fractions, so `threshold` is an integer and `free_percent` is text with two decimals, cut off (`"5.99"` for 5.999), so a figure below its threshold never reads as the threshold.
   `free_percent` of a release is null where the hub read no figure: the causes `no_figure`, `switch_off`, `access`, `quota_wait` and `ended`, and `urgency` for a task that is `urgent` now (a raise to `low`, `normal` or `high` carries the figure, as `figure` does).
   The continued turn keeps the audit `session.continued` of the runner (cause `model`, HOT-28).
2. Log lines `urgency.held`, `urgency.released` and `urgency.sweep` (logger `agent_hub.scheduler`, beside `access.chosen`).
3. The hub's textfile (08-monitoring.md section 3): `agent_hub_urgency_holds{urgency}` (gauge, the open holds of live sessions) and `agent_hub_urgency_holds_total{urgency}` (counter, every hold so far), each with a line for `low`, `normal` and `high`, written only while the switch is on.
   No alert: a hold is the intended behaviour.

### 9. The switch

1. `urgency_quota_pause` in `src/agent_hub/features.json` and `agent_hub.features.FEATURES`; `GET /v1/config` publishes it (`features.urgency_quota_pause`).
2. The rule reads it from the bound hub configuration (`agent_hub.scheduler.settings.AccessSettings.features`).
   Switched off, the rule adds no work to a decision: no statement of the rule, no read of a rights profile, no verdict (`access._over`).
   Only a decision after the answer (§4 point 4) whose current order is still held (its reason `urgency_hold`) reads that session's open hold and ends it with the cause `switch_off`; a decision inside a request leaves such an order as it is.
   Every other open hold of a live session is ended by the job `urgency.sweep` within 60 s, which runs whatever the switch says (`urgency.jobs.switched_off`).
   It reads the open holds without a lock and then works one task at a time, in a short transaction of its own, as the periodic review decides one session at a time (`occasions.review`).
   In that transaction it ends the task's holds with one `UPDATE ... RETURNING` each under the task's row lock, audited as every release (`urgency.store.end_task`), and decides again for their sessions (`access.decide_again`).
   That decision gives the walk's order, clears the session's wait and derives the task again, as every release does; the frames and notifications go out after the commit.
   So the job holds a task row, the lock of the audit chain and the access lock only for the holds of one task at a time (ADR-1191 §3), and a task that fails is logged and stops no other.

### 10. Known limits

1. **Credit first in the attention record of a quota wait.**
   ADR-081 §4 point 6 says the credit reason is shown first, but rule 2a of `agent_hub.attention.derive` shows `blocked/quota_wait` for a quota wait also while the organization's credit is used up (the credit only takes the choice of DFX access away).
   A hold of this rule follows the ADR and shows `needs_decision/credit_empty`; the quota wait keeps its present record.
2. **The words of the device are those of a model quota wait.**
   The runner suspends a held session with the reason `model_quota_exhausted`, continues it with the sentence "The model quota is available again", and audits `session.continued` with the cause `model`.
   Only the hub's records name the hold: the attention record, `urgency_hold` of the task, `hub.urgency_hold` and the audit of §8.
3. **A deferred subscription counts 0 %.**
   A subscription the hub defers for a few minutes after a refusal of its provider counts 0 % in the hub's net free figure, as on the page "My subscriptions".
   The rule uses that one figure unchanged (§1), so while an organization's only measured subscription is deferred its figure is 0 %, and the rule holds its tasks below `urgent`, for at least the minimum hold of §3 point 2.
4. **The figure is up to about a minute old.**
   A decision reads the figure the job kept at its last pass (§1 point 4), so a hold begins or ends up to about a minute after the figure crossed a threshold, and the first session of an organization on its subscriptions, or the first after the switch was turned on, is held at the earliest after the job's next pass.
   The minimum hold of §3 point 2 stays the hysteresis; a figure the job no longer keeps holds nothing after five minutes (`urgency.rule.STALE`).

## Alternatives considered

- **One mean over the subscriptions of both agent programs** (the amendment of 2026-12-27).
  Rejected: a session runs only on its own program's subscriptions.
  One mean would hold a task whose program has plenty left because the other one is used up, and let a task run on while its own program is used up because the other one is free.
- **A pause signal of its own to the device** (a field `hold` in the device state, a reason of its own in the runner).
  Rejected: the order's wait does exactly this already, and a field of its own adds device code without a decision the device may take.
  What the device says to the continued session is the sentence of an available access; the hub's records name the hold.
- **A second computation of the figure in the rule.**
  Rejected by the owner's rule: one figure, extended in `summary` only.
- **The figure per viewer of the task's owner.**
  Rejected: it counts the owner's own subscriptions, which the organization's other sessions do not use.
- **Always the `general` variant.**
  Rejected: a session on a model with a week of its own draws on that week, and the choice of its subscription ranks by that variant already.
- **A band (pause below the threshold, continue at the threshold plus some points).**
  Rejected: it moves the owner's threshold; the minimum hold bounds the flapping as well and keeps the threshold literal.
- **Fail closed without a figure.**
  Rejected: a gap of the measurement would stop every task that is not `urgent`.
- **Holding subagents and other access kinds too.**
  Rejected: a subagent is never paused (ADR-081 §4 point 4), and the other kinds draw on no subscription of the organization.

## Consequences

- Hub migrations `20261214121724_urgency_hold` and `20261215092422_urgency_figure`: the two tables of §6, additive.
- A new hub area `agent_hub.urgency` (`rule`, `store`, `task_fields`, `signals`, `jobs`); `agent_hub.subscriptions.summary` gains `org_rows` and `org_figure`; `agent_hub.models.access` lays the hold over the walk and records it.
- `access.decide`, `decide_again` and `decide_placed` take the mode `after_answer` (§4 point 4); without it, the default, the rule only reads.
- Two new hub tables, `hub.urgency_hold` and `hub.urgency_figure` (§6); the reads of §7 show a stored figure at most about a minute old, never one of an earlier period of holds, instead of computing it per request.
- The agent tool reads the two fields in `agent_platform.urgencyhold`.
- No change of the runner or the guest.
- Contracts, with the change note `changes/URGENCY-HOLD.md`:
  - the attention reason `urgency_hold` and the next action `urgency` (`enums/attention.json`, `api/objects.json`);
  - `urgency_hold` of the task answer and `urgency_holds` of `api/subscriptions-summary.response.json`;
  - `features.urgency_quota_pause` of `api/config.response.json`;
  - the reason `urgency_hold` and the trigger `urgency` in the description of `access_cause` (`common.json`);
  - the audit actions of §8 (`audit/`, `enums/audit-actions.json`).
- Specification:
  - 02-data-model.md §2.4 (`urgency_hold`);
  - 03-api.md §4.6.0 (attention), the task answer of §4.6, §4.8 (`GET /v1/me/subscriptions/summary`), §6.1 (the cause of an order) and the audit actions;
  - 05-runner.md §10 (a wait the hub orders while an access is usable);
  - 06-web.md §2.4 (`/subscriptions`), §4.0 (the reason, the tiles and "My subscriptions") and §5.1c (the line of the task page);
  - 08-monitoring.md §3 (the metrics) and 11-agent-access.md (the tool's output).
- The texts that say a session waits only while no access is usable change with this decision: ADR-081 §4 point 3, ADR-818 §6, the docstring of `agent_hub.attention.derive` (rule 2a) and 05-runner.md §10.

## Amendment of 2026-12-21: only the subscriptions the held sessions may run on

Section 1 point 1 counted every further subscription the one rule releases for the organization, also one whose owner's records no device of its sessions opens.
On 2026-12-21 three such subscriptions read 100 % free and raised the figure, although no task of the organization ran on them.
Such a subscription is excluded `not_eligible` in every decision of a session's access (ADR-818, `agent_hub.models.access._shared` with `credentials.eligibility.eligible_owners`), so it is no quota of the sessions the rule holds.

- The figure counts a further subscription only when its owner's records one of the devices opens on which a live main session of the organization runs (`urgency.rule.DEVICES`, `summary.org_rows` with `devices`).
  Every such session may be held at its next decision (section 2), also one whose first order is not recorded yet, and every open hold belongs to one of them.
- Without a live main session on a device the figure counts every further subscription as before: no session is decided then.
- The token files of a granted organization counted as before until 2026-12-27; since then the figure has none and depends on the devices of those sessions.
- The rows of `hub.urgency_figure` stored before this change are replaced by the next pass of the job `urgency.sweep` (every 60 s), and a row older than `urgency.rule.STALE` is no figure anyway: no migration is needed.

## Amendment of 2026-12-27: one rule for both agent programs

The subscriptions of the second agent program are treated as those of the first everywhere, so the rule judges the main sessions of both.

- There is one rule: the thresholds, the minimum hold, the next look, the exemptions of section 2 and of ADR-1517, the causes, the records and the texts are the same for a session of either program.
- The figure is kept per quota a session can draw on (`urgency.rule.VARIANTS`): `general` and `fable` over the subscriptions of the first program, `openai` over those of the second.
  Each is the headline of section 1 over its subscriptions, with the same weights (`summary.org_figure` with `provider`).
- A session is judged by the variant it draws on (`Subject.variant`): the family of the second program when its task is pinned to it, else the variant of its model.
  So a task is neither held while its own program has plenty left because the other one is used up, nor does it run on while its own is used up because the other one is free.
- Of the second program's subscriptions the figure counts those the one rule releases for the organization, which the hub's verdict verifies and a session can run on, as the access decision orders them.
  That is the primary record on a device that opens the organization's records, a further one only on a device that also keeps those records by their ID, and one a person released only on a device that opens those (`shared.records_devices`).
  A limit of the primary record counts under its ID and under the family's key of the organization (`limits.states_of`).
- A part without a reading has no figure, and nothing is held by it (section 3 point 5).
- An order of the second program on the organization's subscription names its source in the decision log like every other one, so it is a moment the organization's subscriptions served (ADR-818 section 6, the end of an outage).
- Hub migration `20261227165416_urgency_second_program` admits the variant in both tables; no row changes, and the hub before it writes and reads only the two former variants.
  The key of `hub.urgency_figure` stays (`org_id`, `variant`): a figure per program in columns of its own would break the upsert of the hub that is being replaced.
- Since 2026-12-28 (pull request #3721) the agent tool names each figure by its provider, as the page does: "Claude", "Claude for Fable" and "ChatGPT".
