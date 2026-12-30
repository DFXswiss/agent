# ADR-4487: Review 1 runs the implementer's agent program, and a refused subagent request says why

Status: Accepted (2026-12-30), under rule [E-104](../KONZEPT.md#e-104): the implementer and Review 1 of a pull request always run on the same agent program.
It amends [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) for a review subagent without a model, [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) for the job `review_1`, and [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) for what tells the two reviews apart.

- [KONZEPT](../KONZEPT.md): [E-104](../KONZEPT.md#e-104), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: a `subagent.request` with the profile `review` and without a `model_id` is a Review 1; the hub starts it on the program of the task's implementer and never on another one.
  A `subagent.request` the hub refuses for its model names the parameter, the reason and the allowed models.

(Numbered after its pull request, `adr/README.md`.)

## Context

A task the hub chose the program for lets each subagent without a model go through the choice among the programs.
A Review 1 could therefore start on the other program than the implementer.
A task whose program was named kept its program for every subagent already.

A `subagent.request` for a model of the other program was refused with `params_invalid` alone.
The check H4b (`agent_hub.operations.register`) finds the model outside the task's combination, but the hub's answer held only the code, and the runner turned it into the general sentence of that code.

## Decision

### Which request is a Review 1

1. The rights profile `review` without a `model_id`.
   Review 2 always names its model (ADR-1882), so the hub needs no new parameter.
2. A Review 1 may name a model of the implementer's program; the session rules tell a session never to name one of another program.

### Which program it runs

1. The implementer is the session of the task whose accepted `github.push` is the newest among the task's newest 1000 operations.
   Without one it is the requesting session.
2. Where that session runs the task's own program, the reviewer does too, without a choice.
3. Where it runs another one, the reviewer gets a combination of its own with that program and waits for a device of it.
4. Where no device of the workgroup opens an access of that program, the request is refused with `combination_unavailable`.
5. The next attempt of such a reviewer keeps the program, or the attempts end.

The model the platform shows for Review 1 is the one of the reviewer's own session, so it follows the program.
The coordinator's job `review_1` names no `model_id` for the same reason.

### What a refusal says

1. The answer of the registration carries `child_refused` with the reason, the program, the access kind and the allowed models ([CHILD-REFUSED](../../../contracts/changes/CHILD-REFUSED.md)).
2. The session reads the parameter `/model_id`, why it is refused and which models are allowed.

### What is allowed

Nothing changes here; this is what check H4b does.

| Request | Task with a combination | Task without one |
| --- | --- | --- |
| no `model_id` | runs | runs |
| a model the task's program and access kind run | runs | runs when the catalog offers it |
| a model of the other program, any profile but `review` | `params_invalid` | runs when the catalog offers it |
| the preferred or base model of Review 2, profile `review` | runs, also on the other program (ADR-1882) | runs when the catalog offers it |
| a model no access kind of the catalog offers | `params_invalid` | `model_not_allowed` |

## Limits

- The hub cannot tell which pull request a review is for, because a registration names no parameters.
  In a task whose implementers run both programs the newest push decides; for another pull request the session names a model of its implementer's program.
- The hub does not refuse a Review 1 that names a Review 2 model of the other program: it reads such a request as a Review 2.
- A repeated registration answers the code alone; the runner then names the parameter and the reason without the list.

## Alternatives

- A new parameter that names the review run or the pull request: the hub would learn more in clear than it needs, and older sessions would not send it.
- Always the program of the requesting session: an orchestrator may run another program than the subagent that implemented.
- Fall back to the other program without an access: the rule forbids it.
- New error codes for the refusals: the list is closed, and older runners know none of them.
