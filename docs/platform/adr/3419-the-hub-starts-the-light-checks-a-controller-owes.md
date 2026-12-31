# ADR-3419: The hub starts the light checks a CI controller owes a reviewed head

Status: Accepted (2026-12-27), on the owner's order of 2026-12-27 that no open pull request may rest.
Points 2 to 7 made exact on the same day (DFXswiss/agent#3539), point 6 on 2026-12-28 (DFXswiss/agent#3596, DFXswiss/agent#3607), and points 5 and 6 once more on that day.
Points 6 and 7 changed on 2026-12-28 (DFXswiss/agent#3704), and point 6 twice more on that day (DFXswiss/agent#3728, DFXswiss/agent#3706).
It extends [ADR-889](889-one-ci-start-rule.md) and [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md).

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: Where the platform runs the light checks of a repository itself, the hub orders their start when they have not begun two minutes after the Review 1.
  It orders again until they have begun, without a person and without a session, and never starts a heavy check.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The light checks start in two ways: the hub dispatches GitHub workflows (`prflow.dispatch`), or, for the repositories of `light.PLATFORM` (DFXswiss/backend), the CI controller of a device starts them on the clean Review 1 record.
- In the second way the hub started nothing, because the start was the controller's alone.
  When the controller did not start, the coordinator named the head late (`light_late`) and ordered nothing.
- DFXswiss/backend#7269 rested that way on 2026-12-27.
  Its Review 1 was carried to the head at 15:38 UTC, and its checks started at 17:28 UTC, after a person had ordered them.
  Why the controller did not start by itself is not known: its log lies on its device only.
- The repair of DFXswiss/agent#3314 concerns the first way and never acts for these repositories.
- The hub keeps of a commit status its state and the time of its newest post, never its text.
  The controller posts `agent/ci` as `pending` already when it takes a head that still waits for its Review 1, and again on every change.
- The hub keeps no content of a file, so it does not know which checks `.agent/ci.json` of the base names and which of them are heavy.
  The CI controller reads that definition for every head it follows.

## Decision

1. The job `cistart.owed` (`agent_hub.cistart.jobs`) runs every 60 s and orders the start of the light checks of every head that is owed one.
2. A head is owed one when all of these hold:
   - its pull request is open in a listed, coordinated repository of `light.PLATFORM`, belongs to a task and has no conflict;
   - its Review 1 has no defect and is older than two minutes, whether it was recorded for the head or carried to it;
   - its light checks have not begun (point 3);
   - no start of the head is open, and in the task's workgroup none ended as taken within the last ten minutes or as refused within the last hour.
     Both times count from the end of the start.
3. The light checks have begun (`agent_hub.coordinator.light_begun`) when the status `agent/ci` was posted after the head's first clean Review 1 and is final, or is `pending` and changed within the last two hours.
   - For a review carried to the head, the time it was carried counts.
   - The Review 1 releases the light checks, so an older status, `pending` or final, says nothing about them.
   - The controller starts no check again that passed or failed on the head, so an order for checks that all ended before the review brings no new status.
     A final status older than the review therefore counts as well once a controller took an order the hub made after that review, which ends the wait after one taken order.
     A refused or expired order and a member's start end no such wait.
   - A running check is silent for at most the 90 minutes a CI VM works, and a wait the hub's retry schedule sets lasts at most an hour.
     A check that waits 15 minutes for room raises an alert of its own, so no normally queued start stays unchanged for two hours.
   - Amended on 2026-12-30 ([ADR-4550](4550-the-ci-controllers-checks-show-as-running.md)): the App's newest check run `agent/ci` says it as well.
     A `queued` one has not begun, one that is `in_progress` has, whenever it started, and one that ended counts like a final status.
4. The alarm `light_late` reads the same answer, so it stays until the checks have begun and comes back when they stopped.
5. The order is a row of `hub.ci_start` in the workgroup of the responsible task and has no actor.
   The statement that writes it asks the whole of point 2 again for its head, under the lock of the pull request's starts, and only a row it wrote is audited.
   A member's start, a push or a withdrawn review in between therefore leaves no second and no outdated order.
6. The device reads the hub's orders in a list of their own (`automatic`), without check names, and in the members' list `starts` as well, by the same ID and with the names of `light.PLATFORM`.
   A controller that reads `automatic` takes the order once and ignores those names.
   A controller from before that list reads only `starts` and starts the named checks.
   The controller is a program of its own that is updated by hand, so without the second place a release of the hub leaves it without any order of the hub.
   The controller starts for them every light check of the definition it follows the head with, and never a heavy one.
   It ends an order as `unknown_check` when that definition has no light check.
   An order a controller from before this list saved with names becomes one for the light checks as long as its end was not asked.
   While the controller cannot read the hub's list, it asks no start's end for the first time, so such an order never starts under its old names.
   That wait lasts until a read succeeds, however long the reads fail: the hub's expiry does not end it, but the first read that succeeds no longer lists an order that expired meanwhile, and the controller drops it.
   An order whose `taken` that older controller had asked and whose answer was lost is no longer in the hub's list, so the answer to the repeated end says with `automatic` that the hub ordered it.
   It then becomes one for the light checks as well, whatever names it was saved with.
   While the answer does not say it, because the hub or the runner is older, such a start starts nothing and its end is asked again.
   When the hub had recorded that `taken`, it confirms it again also after the hour of the expiry, and the checks start if the pull request is still open at that head.
   A check name the definition does not hold refuses a start only once the hub's list says that a member asked for it.
   Until then the start waits, at most until the hub no longer lists it, because the names an older hub gave its own order may have been renamed since.
   A refusal an older controller saved for such a name is not sent again after the update: the start is judged anew while the hub lists it, else it is dropped.
   Members' starts stay as they are, and an open order of the hub makes none of them a duplicate.
   They come first in the device's page of 20 entries, and the hub's orders fill the places that are left, two entries each.
   When more of the hub's orders wait than fit, they take turns every five minutes, so ten orders no controller takes no longer hide an eleventh until it expires.
   With many more waiting at once, or few places beside the members' starts, one may still expire unseen; the hub then orders it again (point 7).
7. It is repeated for as long as the checks have not begun: an order nobody takes ends after an hour, and the next pass orders again.
   The job `cistart.ended` runs every 60 s and ends every open start that no controller can take any more, a member's as well.
   The state names why: `not_open` when the pull request closed, `not_the_head` when its head was pushed over, `expired` after the hour.
   Each end is audited `pr.ci_start` `ended` with the actor kind `hub`.
8. Every order is audited `pr.ci_start` `requested` with the actor kind `hub`, and the Agent API shows it among the starts of the pull request.
9. The job reads only what the hub holds and asks GitHub nothing.
   It has no switch of its own.

## Consequences

- A silent controller delays the light checks by about three minutes instead of without end.
- A controller that stops after it posted `agent/ci` for a reviewed head delays them by at most about two hours.
  Within that time the hub cannot tell a queued check from a running one, and the alarm is silent.
- An order for a head whose checks run after all is harmless: the controller starts no check twice that is open, passed or failed.
- A controller that stops right after it took an order for a head with a final status from before the review is not noticed.
  The hub cannot tell that case from checks that had all ended before.
- While no controller runs at all, the order waits, and it is taken when one returns.
- A controller from before the list `automatic` starts the checks `light.PLATFORM` names for the hub's orders, with any runner, so it needs no update for them.
  From 2026-12-28 08:49 UTC until this change it started nothing, because the hub listed its orders in `automatic` alone.
- A newer controller beside a runner from before that list still starts nothing for the hub's orders, because that runner does not relay whose start it is.
  The hub records such an order as taken, and a final status from before the review then counts as begun (point 3), so neither a further order nor the alarm follows.
  The runner of that device has to be updated.
- The check names in `light.PLATFORM` are what the Agent API shows of an order and what such an older controller starts.
  A light check of the base that is renamed or becomes heavy is therefore changed there as well while such a controller may run.
- No start stays open for ever: one that no controller can take ends with its reason in one of the next runs of `cistart.ended`, which ends at most 100 per minute.
- `hub.ci_start.actor_id` (uuid) may be null.

## Alternatives

- A job for the session of the pull request: a session may not start these checks, and the owner's order needs neither a session nor a person.
- A repair in the controller alone: its cause is not known, and a controller that is down could not repair itself.
- GitHub workflows for these repositories: no runner takes them.
- The names of `light.PLATFORM` alone in the order: a check the base made heavy would then start without a person's order.
  In `starts` they stand beside `automatic`, so this holds only for a controller from before that list, and only until `light.PLATFORM` is changed.
- A mark on the order in the members' list in place of the list `automatic`: an older runner drops the mark, and a current controller then starts the named checks, heavy ones too.
- The orders in `automatic` alone: a controller from before that list ignores them without a word, and the heads rest until somebody updates it on its device.
- The VMs the devices report (`hub.workvm_assignment`) as the proof of a running check: they are samples behind a switch, so a missing row proves nothing.
