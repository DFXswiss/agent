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
2. The session rules tell a session to name no model for a Review 1.
   A named model is judged like that of any subagent ("What is allowed" below), by the task's program and not by the implementer's.

### Which program it runs

1. The implementer is the session of the task whose accepted `github.push` is the newest among the task's newest 1000 operations.
   Without one it is the requesting session.
2. Where that session runs the task's own program, the reviewer does too, without a choice.
3. Where it runs another one, the reviewer gets a combination of its own with that program and waits for a device of it.
4. Where that other program has no access any device of the workgroup opens, the request is refused with `combination_unavailable`.
   On the task's own program a missing access is handled as for every session of the task: the reviewer is created and its access decision says what is missing.
5. The next attempt of such a reviewer keeps the program, or the attempts end.

The model the platform shows for Review 1 is the one of the reviewer's own session, so it follows the program.
The coordinator's job `review_1` names no `model_id` for the same reason.

### What a refusal says

1. The answer of the registration carries `child_refused` with the reason, the program, the access kind and the allowed models (`contracts/changes/CHILD-REFUSED.md`).
2. The session reads the parameter `/params/model_id`, why it is refused and which models are allowed.

### What is allowed

Which models are allowed does not change; this is how check H4b judges a request of a task with a combination of the first or second program.

| Request | Answer |
| --- | --- |
| no `model_id`, profile `review` (Review 1) | runs; `combination_unavailable` where the implementer's is not the task's program and has no access |
| no `model_id`, any other profile | runs, on the program ADR-1027 section 5 chooses |
| a model the task's program and access kind run | runs |
| a model of the other program | `params_invalid`, with every profile, except the next row |
| profile `review` with a model of Review 2 | as ADR-1882 decides it, see below |
| a model no access kind of the catalog offers | `params_invalid` |

ADR-1882 lets the preferred model of Review 2 run on its own program while that model is in effect, and starts the base's model in its place for the reasons that ADR names.
While the preferred model is not in effect, it is a model of the other program like any other for a task of the first program.

A task without a combination takes every model the catalog offers for some access kind and answers `model_not_allowed` for any other.

## Limits

- The hub cannot tell which pull request a review is for, because a registration names no parameters.
  In a task whose implementers run both programs the newest push decides, so a Review 1 of an earlier pull request can start on the other program.
  A named model is no way around it, because a model of the other program is refused; a Review 1 ordered before another program pushes runs right.
- The hub does not refuse a Review 1 that names a Review 2 model of the other program: it reads such a request as a Review 2.
- A repeated registration answers the code alone; for `params_invalid` the runner then names the parameter and the reason without the list, for the two other codes it says their general sentence.

## Alternatives

- A new parameter that names the review run or the pull request: the hub would learn more in clear than it needs, and older sessions would not send it.
- Always the program of the requesting session: an orchestrator may run another program than the subagent that implemented.
- Fall back to the other program without an access: the rule forbids it.
- New error codes for the refusals: the list is closed, and older runners know none of them.
