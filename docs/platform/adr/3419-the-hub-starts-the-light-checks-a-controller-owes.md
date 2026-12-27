# ADR-3419: The hub starts the light checks a CI controller owes a reviewed head

Status: Accepted (2026-12-27), on the owner's order of 2026-12-27 that no open pull request may rest.
It extends [ADR-889](889-one-ci-start-rule.md) and [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md).

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: Where the platform runs the light checks of a repository itself, the hub orders their start when the CI controller has not taken a reviewed head after two minutes.
  It orders again until the checks are there, without a person and without a session.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The light checks start in two ways: the hub dispatches GitHub workflows (`prflow.dispatch`), or, for the repositories of `light.PLATFORM` (DFXswiss/backend), the CI controller of a device starts them on the clean Review 1 record.
- In the second way the hub started nothing, because the start was the controller's alone.
  When the controller did not start, the coordinator named the head late (`light_late`) and ordered nothing.
- DFXswiss/backend#7269 rested that way on 2026-12-27.
  Its Review 1 was carried to the head at 15:38 UTC, and its checks started at 17:28 UTC, after a person had ordered them.
  Why the controller did not start by itself is not known: its log lies on its device only.
- The repair of DFXswiss/agent#3314 concerns the first way and never acts for these repositories.

## Decision

1. The job `cistart.owed` (`agent_hub.cistart.jobs`) runs every 60 s and orders the start of the light checks of every head that is owed one.
2. A head is owed one when all of these hold:
   - its pull request is open in a listed, coordinated repository of `light.PLATFORM`, belongs to a task and has no conflict;
   - its Review 1 has no defect and is older than two minutes, whether it was recorded for the head or carried to it;
   - the status `agent/ci` is not on the head;
   - no start of the head is open, none was taken within ten minutes and none was refused within an hour.
3. The order is a row of `hub.ci_start` in the workgroup of the responsible task, which names the light checks and has no actor.
   The controller takes it like a member's start, so nothing changes on the devices.
4. It is repeated for as long as the checks are missing: an order nobody takes ends after an hour, and the next pass orders again.
5. Every order is audited `pr.ci_start` `requested` with the actor kind `hub`, and the Agent API shows it among the starts of the pull request.
6. The job reads only what the hub holds and asks GitHub nothing.
   It has no switch of its own.

## Consequences

- A silent controller delays the light checks by about three minutes instead of without end.
- While no controller runs at all, the order waits, and it is taken when one returns.
- `light.PLATFORM` names the light checks of each repository.
  A renamed check must be renamed there too, or the controller refuses the order as `unknown_check`.
- `hub.ci_start.actor_id` (uuid) may be null.

## Alternatives

- A job for the session of the pull request: a session may not start these checks, and the owner's order needs neither a session nor a person.
- A repair in the controller alone: its cause is not known, and a controller that is down could not repair itself.
- GitHub workflows for these repositories: no runner takes them.
