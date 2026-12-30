# ADR-4487: Review 1 runs the implementer's agent program, and a refused subagent request says why

Status: Accepted (2026-12-30), under rule [E-104](../KONZEPT.md#e-104): the implementer and Review 1 of a pull request always run on the same agent program.
It amends [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) for a review subagent without a model, [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) for the job `review_1`, and [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) for what tells the two reviews apart.

- [KONZEPT](../KONZEPT.md): [E-104](../KONZEPT.md#e-104), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: a `subagent.request` with the profile `review` and without a `model_id` is a Review 1; the hub starts it on the program of the implementer of its pull request and never on another one.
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

1. The request names the pull request it is for (`pull_request`), and the hub learns it by its opaque link tags alone (`contracts/changes/REVIEW-1-PULL.md`).
   The implementer is the session of the workgroup that pushed to that pull request last, however long ago.
   A device that knows the pull request of a push reports it within seconds; until it has, for at most two minutes, the newest push of the task counts for the named one.
   A device that never opened or read the pull request reports nothing for its pushes: where the named one is the only pull request linked to the task, the newest push of the task counts for it without a time limit.
   Of pushes that overlap, the one that ended last is the newest.
   Without a named pull request, or for one no session is known to have pushed to, it is the session of the task that pushed last, else the requesting one.
2. Where that session runs the task's own program, the reviewer does too, without a choice.
3. Where it runs another one, the reviewer gets a combination of its own with that program and waits for a device of it.
4. Where that other program has no access any device of the workgroup opens, the request is refused with `combination_unavailable`.
   On the task's own program a missing access is handled as for every session of the task: the reviewer is created and its access decision says what is missing.
5. The next attempt of such a reviewer keeps the program, or the attempts end.

The model the platform shows for Review 1 is the one of the reviewer's own session, so it follows the program.
The coordinator's job `review_1` names no `model_id` for the same reason, and it names the pull request.

The record of Review 1 names the models of its lanes, and the page of the pull request shows them.
The hub refuses a Review 1 that names a model neither the giving session nor one of its direct children that worked runs or began with (`review_model`).
A child that never worked, as a failed start, ran no model and is left out.
The hub judges by the models the devices reported, and judges nothing while one of them is unknown.
The read takes at most 101 children and stays in the index `session_parent`, because it runs while the row of the pull request is held.
Measured at the hub in a test VM of 4 cores beside 100,000 other sessions (run tr-40babb25bbc0): with 100 and with 5,000 children the slowest of 40 reads took 0.8 ms, and the slowest of 480 registrations 67.7 ms.
In the run before it on a slow VM (tr-0420ca844438) one registration took 100.4 ms; which statement took the time is not known, and it did not come again.

The lookup of the implementer reads one row from the end of each of two partial indexes, `pr_involvement_pushed` per key epoch and `operation_task_pushed`, so neither read grows with the task or the pull request ([E-87](../KONZEPT.md#e-87)).
For a push without a report it also reads the links of the task (`pr_link_task`), at most 66: one more than the tags one pull request can have.
Measured at the hub in a test VM of 4 cores, with 70,000 operations of the task, 20,000 pushes to the named pull request, 66 links and 65 tags (run tr-774544492eaf): the slowest of 240 registrations of a Review 1 took 93.7 ms and the slowest lookup 1.6 ms.
Of 240 registrations of another subagent beside them, whose path this decision does not change, several were over the limit of 100 ms, the slowest with 111.9 ms; on a faster VM (tr-21c9773a52bb) the slowest of the two kinds took 58.3 and 78.8 ms.
Two registrations of earlier runs of the scene were over the limit as well: one of 122.1 ms with a lookup of at most 0.94 ms (tr-6aef9f13cca5), whose cause is not known, and one whose `COMMIT` alone took 222.4 ms on the disk of the VM (tr-98ad6d8b2249).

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

- A Review 1 that names no pull request, also one of an older runner, follows the newest push of its task, which can be one to another pull request.
- The newest push decides, whoever made it: a session that only takes the base branch in or adds CSV rows and pushes counts as the implementer from then on.
  A `github.rebase` does not count.
- For at most two minutes after a push the hub does not know its pull request, and a push to another pull request of the task can decide meanwhile.
  Only the newest push of the task is looked at: a slightly older one the hub does not know the pull request of yet can be missed until its report arrives.
- In a task with several pull requests, or for a pull request not linked to the task, a push from a device that does not know the pull request counts for two minutes only; the last reported push decides afterwards.
  In a task with one pull request, a later push to a branch without a pull request counts for that one.
- A Review 1 whose session has more than 100 direct children is not judged by its models.
- The record check knows the first and the present model of the giving session and its direct subagents: it also refuses a model that only a deeper subagent ran, or one a session changed to and left again.
- A task whose program a person named, or one without a combination, runs every subagent on its own program ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 5), also the reviewer of a pull request another task pushed to.
- A device without the workgroup key of an old epoch cannot name the tag of a pull request last pushed under it; the task's newest push decides then.
- The hub does not refuse a Review 1 that names a Review 2 model of the other program: it reads such a request as a Review 2.
- A repeated registration answers the code alone; for `params_invalid` the runner then names the parameter and the reason without the list, for the two other codes it says their general sentence.

## Alternatives

- A new parameter that names the review run: Review 2 always names its model, so it would say nothing new.
- The repository and number of the pull request in clear: the hub needs only the tag it keeps already ([ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md)).
- The newest push of the task alone, as #4487 built it: in a task whose implementers run both programs it gave the wrong program to a review of an earlier pull request.
- Correct the models of a record instead of refusing it: the record is the reviewer's statement, and the hub changes none.
- Always the program of the requesting session: an orchestrator may run another program than the subagent that implemented.
- Fall back to the other program without an access: the rule forbids it.
- New error codes for the refusals: the list is closed, and older runners know none of them.
